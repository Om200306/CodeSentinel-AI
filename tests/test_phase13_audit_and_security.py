from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import (
    AuditLog,
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    ReviewMemory,
    User,
)
from app.services.audit_service import audit_service, sanitize_audit_metadata
from app.services.auth_service import ACCESS_COOKIE_NAME, auth_service


def _setup_test_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_get_db():
        db = session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    return engine, session_local


def _seed_env(db):
    sa = User(github_user_id=1, username="superadmin", role="admin", platform_role="super_admin")
    org_admin = User(github_user_id=2, username="orgadmin", role="developer", platform_role="user")
    owner = User(github_user_id=3, username="repoowner", role="developer", platform_role="user")
    dev = User(github_user_id=4, username="repodev", role="developer", platform_role="user")
    outsider = User(github_user_id=5, username="outsider", role="developer", platform_role="user")
    db.add_all([sa, org_admin, owner, dev, outsider])
    db.flush()

    org = Organization(name="Acme", slug="acme", status="active", created_by_user_id=sa.id)
    other_org = Organization(name="Other", slug="other", status="active", created_by_user_id=sa.id)
    db.add_all([org, other_org])
    db.flush()

    db.add_all([
        OrganizationMember(organization_id=org.id, user_id=org_admin.id, role="org_admin"),
        OrganizationMember(organization_id=org.id, user_id=owner.id, role="member"),
        OrganizationMember(organization_id=org.id, user_id=dev.id, role="member"),
        OrganizationMember(organization_id=other_org.id, user_id=outsider.id, role="org_admin"),
    ])
    db.flush()

    repo = Repository(
        organization_id=org.id,
        owner_user_id=owner.id,
        github_repo_id=7001,
        name="api",
        full_name="acme/api",
        html_url="https://github.com/acme/api",
        is_private=True,
        status="active",
    )
    db.add(repo)
    db.flush()

    db.add_all([
        RepositoryMember(organization_id=org.id, repository_id=repo.id, user_id=owner.id, role="owner"),
        RepositoryMember(organization_id=org.id, repository_id=repo.id, user_id=dev.id, role="developer"),
    ])
    db.commit()
    return sa, org_admin, owner, dev, outsider, org, other_org, repo


def test_audit_metadata_secret_redaction_and_retention_pruning():
    cleaned = sanitize_audit_metadata({
        "access_token": "ghp_secretvalue1234567890",
        "nested": {
            "private_key": "-----BEGIN RSA PRIVATE KEY-----\nSECRET\n-----END RSA PRIVATE KEY-----",
            "note": "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
            "error_code": "http_403",
        },
        "list_vals": ["postgresql://user:supersecret@db.internal:5432/prod"],
    })
    assert cleaned["access_token"] == "[REDACTED]"
    assert cleaned["nested"]["private_key"] == "[REDACTED]"
    assert "eyJhbGciOi" not in cleaned["nested"]["note"]
    assert cleaned["nested"]["error_code"] == "http_403"
    assert "supersecret" not in cleaned["list_vals"][0]

    engine, session_local = _setup_test_db()
    try:
        with session_local() as db:
            old_entry = AuditLog(
                action="auth.logout",
                target_type="auth_session",
                target_id="old",
                metadata_json={},
                created_at=datetime.now(UTC) - timedelta(days=400),
            )
            new_entry = AuditLog(
                action="auth.oauth_login_succeeded",
                target_type="user",
                target_id="1",
                metadata_json={},
                created_at=datetime.now(UTC),
            )
            db.add_all([old_entry, new_entry])
            db.commit()

            deleted = audit_service.prune_expired_audit_logs(db, retention_days=365)
            assert deleted == 1
            remaining = db.query(AuditLog).all()
            assert len(remaining) == 1
            assert remaining[0].action == "auth.oauth_login_succeeded"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_audit_log_rbac_and_admin_security_readiness():
    engine, session_local = _setup_test_db()
    try:
        with session_local() as db:
            sa, org_admin, owner, dev, outsider, org, _other_org, repo = _seed_env(db)
            db.add(
                ReviewMemory(
                    repository_id=repo.id,
                    fingerprint="fp-1",
                    file_path="app.py",
                    category="security",
                    severity="high",
                    title="Test",
                    description="Desc",
                )
            )
            db.commit()

        active_user = {"user": sa}
        app.dependency_overrides[get_current_user] = lambda: active_user["user"]

        with TestClient(app) as client:
            # Super Admin triggers status change and clears memory -> both recorded with request_id
            r_status = client.patch(
                f"/admin/users/{dev.id}/status",
                json={"is_active": False},
                headers={"X-Request-ID": "req-phase13-admin"},
            )
            assert r_status.status_code == 200

            r_re_enable = client.patch(
                f"/admin/users/{dev.id}/status",
                json={"is_active": True},
            )
            assert r_re_enable.status_code == 200

            # Owner clears memory -> repository audit recorded
            active_user["user"] = owner
            r_clear = client.delete(
                f"/memory/{repo.id}",
                headers={"X-Request-ID": "req-phase13-owner"},
            )
            assert r_clear.status_code == 200

            # Developer cannot view repo audit logs, org audit logs, or admin audit logs
            active_user["user"] = dev
            assert client.get(f"/repositories/{repo.id}/audit-logs").status_code == 403
            assert client.get(f"/organizations/{org.id}/audit-logs").status_code == 403
            assert client.get("/admin/audit-logs").status_code == 403
            assert client.get("/admin/security/readiness").status_code == 403

            # Outsider (different org) cannot view org or repo audit logs
            active_user["user"] = outsider
            assert client.get(f"/organizations/{org.id}/audit-logs").status_code in (403, 404)
            assert client.get(f"/repositories/{repo.id}/audit-logs").status_code in (403, 404)

            # Org Admin CAN view organization audit logs (not admin endpoints)
            active_user["user"] = org_admin
            r_org_audit = client.get(f"/organizations/{org.id}/audit-logs")
            assert r_org_audit.status_code == 200
            assert any(item["action"] == "memory.cleared" for item in r_org_audit.json()["items"])

            # Repo Owner CAN view repository audit logs
            active_user["user"] = owner
            r_repo_audit = client.get(f"/repositories/{repo.id}/audit-logs")
            assert r_repo_audit.status_code == 200
            assert r_repo_audit.json()["items"][0]["request_id"] == "req-phase13-owner"

            # Super Admin CAN query filtered platform audit logs and security readiness
            active_user["user"] = sa
            r_admin_audit = client.get("/admin/audit-logs", params={"action": "admin.user_status"})
            assert r_admin_audit.status_code == 200
            assert r_admin_audit.json()["total"] == 2
            assert any(i["request_id"] == "req-phase13-admin" for i in r_admin_audit.json()["items"])

            r_readiness = client.get("/admin/security/readiness")
            assert r_readiness.status_code == 200
            body = r_readiness.json()
            assert "checks" in body and len(body["checks"]) >= 8
            assert any(c["id"] == "global_token_fallback_disabled" and c["status"] == "pass" for c in body["checks"])
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_csrf_origin_middleware_blocks_cross_origin_cookie_mutations(monkeypatch):
    engine, session_local = _setup_test_db()
    try:
        with session_local() as db:
            sa = User(github_user_id=10, username="csrfuser", role="admin", platform_role="super_admin")
            db.add(sa)
            db.commit()
            token = auth_service.create_access_token(sa, jti="csrf-jti-1")

        with TestClient(app) as client:
            client.cookies.set(ACCESS_COOKIE_NAME, token)
            # Untrusted cross-site Origin with cookie auth must be rejected (403)
            forged = client.post(
                "/admin/organizations",
                json={"name": "Evil", "slug": "evil"},
                headers={"Origin": "https://evil.example.com"},
            )
            assert forged.status_code == 403
            assert "CSRF" in forged.json()["detail"]

            # Trusted CORS origin succeeds
            trusted = client.post(
                "/admin/organizations",
                json={"name": "Trusted Org", "slug": "trusted-org"},
                headers={"Origin": "http://localhost:5173"},
            )
            assert trusted.status_code == 201

            # In production, missing Origin+Referer on cookie mutation is rejected
            monkeypatch.setattr(settings, "APP_ENV", "production")
            no_origin = client.post(
                "/admin/organizations",
                json={"name": "NoOrigin", "slug": "no-origin"},
            )
            assert no_origin.status_code == 403
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
