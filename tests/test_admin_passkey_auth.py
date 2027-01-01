import base64
from pathlib import Path
import inspect
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.core.rate_limiter import rate_limiter
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import (
    AdminVerificationRequest,
    AuditLog,
    AuthSession,
    Organization,
    OrganizationMember,
    PasskeyCredential,
    User,
)
from app.services.admin_auth_service import admin_auth_service
from app.services.admin_verification_service import (
    VerificationBindingError,
    VerificationExpiredError,
    admin_verification_service,
    hash_secret,
)
from app.services.audit_service import sanitize_audit_metadata
from app.services.auth_service import auth_service
from app.services.email_service import email_service
from app.services.passkey_service import (
    PasskeyCloneDetectedError,
    PasskeyVerificationError,
    VerifiedPasskeyData,
    passkey_service,
)
from app.tasks.email_tasks import (
    build_admin_approval_url,
    decrypt_approval_token_from_queue,
    encrypt_approval_token_for_queue,
)


class FakeRedis:
    """Minimal in-memory Redis stub supporting SETEX, GETDEL, EXISTS, DELETE."""

    def __init__(self):
        self.store: dict[str, str] = {}

    def setex(self, key: str, _ttl: int, value: str) -> None:
        self.store[key] = value

    def getdel(self, key: str) -> str | None:
        return self.store.pop(key, None)

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def exists(self, key: str) -> int:
        return 1 if key in self.store else 0

    def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed

    def close(self) -> None:
        pass


@pytest.fixture
def passkey_env(monkeypatch):
    fake_redis = FakeRedis()
    sent_emails: list[dict] = []

    monkeypatch.setattr(settings, "APP_ENV", "testing")
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "GITHUB_TOKEN_ENCRYPTION_KEY", "test-enc-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "ADMIN_VERIFICATION_EMAIL_ID", "security-approver@example.com")
    monkeypatch.setattr(settings, "ADMIN_VERIFICATION_TOKEN_EXPIRY_MINUTES", 15)
    monkeypatch.setattr(settings, "ADMIN_APPROVER_REQUIRE_PASSKEY", False)
    monkeypatch.setattr(settings, "WEBAUTHN_RP_ID", "localhost")
    monkeypatch.setattr(settings, "WEBAUTHN_RP_NAME", "CodeSentinel AI")
    monkeypatch.setattr(settings, "WEBAUTHN_ALLOWED_ORIGINS", "http://localhost:5173")
    monkeypatch.setattr(settings, "FRONTEND_BASE_URL", "http://localhost:5173")
    monkeypatch.setattr(settings, "ALLOW_GITHUB_PAT_BEARER", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)

    monkeypatch.setattr("app.services.passkey_service.get_redis_client", lambda: fake_redis)
    monkeypatch.setattr("app.services.auth_service.get_redis_client", lambda: fake_redis)
    rate_limiter.reset_memory()

    def _capture_email(**kwargs):
        sent_emails.append({"recipient": settings.effective_admin_verification_email, **kwargs})
        return settings.effective_admin_verification_email

    def _fake_delay(request_id: str, encrypted_token: str):
        raw_token = decrypt_approval_token_from_queue(encrypted_token)
        url = build_admin_approval_url(raw_token)
        sent_emails.append({
            "recipient": settings.effective_admin_verification_email,
            "request_id": request_id,
            "approval_url": url,
            "raw_token": raw_token,
            "encrypted_token": encrypted_token,
        })

    monkeypatch.setattr(email_service, "send_admin_verification_email", _capture_email)
    monkeypatch.setattr(
        "app.tasks.email_tasks.send_admin_verification_email_task.delay",
        _fake_delay,
    )
    monkeypatch.setattr(
        "app.tasks.email_tasks.send_admin_recovery_alert_task.delay",
        lambda *args, **kwargs: sent_emails.append({"alert": args}),
    )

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
    db = session_local()
    try:
        with TestClient(app) as client:
            yield SimpleNamespace(
                client=client,
                db=db,
                redis=fake_redis,
                emails=sent_emails,
                session_local=session_local,
            )
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _mock_webauthn_verify_reg(monkeypatch, cred_id: str = "cred-key-1", sign_count: int = 0):
    monkeypatch.setattr(
        passkey_service,
        "verify_registration",
        lambda **kwargs: VerifiedPasskeyData(
            credential_id=cred_id,
            public_key=b"cose-public-key-bytes",
            sign_count=sign_count,
            aaguid="00000000-0000-0000-0000-000000000001",
            backup_eligible=False,
            backup_state=False,
            device_type="single_device",
            transports=["internal"],
        ),
    )


def test_missing_or_invalid_admin_verification_email_fails_securely(passkey_env, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_VERIFICATION_EMAIL_ID", "")
    with pytest.raises(RuntimeError, match="not configured"):
        _ = settings.effective_admin_verification_email

    with pytest.raises(RuntimeError, match="not configured"):
        admin_auth_service.create_super_admin_bootstrap(
            passkey_env.db, email="root@example.com"
        )

    monkeypatch.setattr(settings, "ADMIN_VERIFICATION_EMAIL_ID", "not-an-email")
    with pytest.raises(RuntimeError, match="invalid"):
        _ = settings.effective_admin_verification_email

    # Ensure send_admin_verification_email deliberately accepts NO recipient override parameter.
    sig = inspect.signature(email_service.send_admin_verification_email)
    assert "to_email" not in sig.parameters
    assert "recipient" not in sig.parameters


def test_token_queue_encryption_url_fragment_and_audit_redaction(passkey_env):
    raw = "super-secret-approval-token-xyz"
    enc = encrypt_approval_token_for_queue(raw)
    assert raw not in enc
    assert decrypt_approval_token_from_queue(enc) == raw

    url = build_admin_approval_url(raw)
    assert "#token=" in url
    assert "?token=" not in url

    cleaned = sanitize_audit_metadata({
        "approval_token": raw,
        "enrollment_secret": "s1",
        "challenge": "c1",
        "attestation": "a1",
        "handoff_code": "h1",
        "public_key": "pk1",
        "safe_field": "ok",
    })
    for key in ("approval_token", "enrollment_secret", "challenge", "attestation", "handoff_code", "public_key"):
        assert cleaned[key] == "[REDACTED]"
    assert cleaned["safe_field"] == "ok"


def test_full_super_admin_bootstrap_enrollment_login_stepup_add_and_revoke(passkey_env, monkeypatch):
    env = passkey_env
    client = env.client
    db = env.db

    # 1. CLI bootstrap creates inactive pending Super Admin and emails ONLY centralized mailbox.
    sa, req, enroll_secret = admin_auth_service.create_super_admin_bootstrap(
        db, email="root@example.com", username="root-admin"
    )
    assert sa.is_active is False
    assert sa.account_status == "pending_enrollment"
    assert sa.auth_policy == "passkey_only"
    assert sa.github_user_id is None
    assert len(env.emails) == 1
    assert env.emails[0]["recipient"] == "security-approver@example.com"
    raw_approval_token = env.emails[0]["raw_token"]
    # Raw approval token must NEVER be stored in DB.
    assert req.token_hash == hash_secret(raw_approval_token)
    assert raw_approval_token not in req.token_hash

    # 2. Preview is strictly read-only (scanner safe).
    prev = client.post("/admin/verification/preview", json={"token": raw_approval_token})
    assert prev.status_code == 200
    assert prev.json()["status"] == "PENDING"
    assert prev.json()["target_email"] == "root@example.com"
    assert prev.json()["requested_role"] == "super_admin"

    # 3. Approve without explicit confirm=true is rejected.
    bad_app = client.post(
        "/admin/verification/approve",
        json={"token": raw_approval_token, "confirm": False},
    )
    assert bad_app.status_code == 400

    # 4. Attempt registration BEFORE approval or without cookie fails.
    bind_res = client.post(
        "/admin/passkeys/enrollment/bind",
        json={"enrollment_secret": enroll_secret},
    )
    assert bind_res.status_code == 200
    assert client.post(
        "/admin/passkeys/register/options",
        json={"request_id": req.id},
    ).status_code == 409  # still PENDING

    # 5. Explicit approval flips PENDING -> APPROVED (does NOT create session).
    ok_app = client.post(
        "/admin/verification/approve",
        json={"token": raw_approval_token, "confirm": True, "decision_note": "Verified on call"},
    )
    assert ok_app.status_code == 200
    assert ok_app.json()["status"] == "APPROVED"

    # Reused approval token fails (409).
    reuse_app = client.post(
        "/admin/verification/approve",
        json={"token": raw_approval_token, "confirm": True},
    )
    assert reuse_app.status_code == 409

    # 6. Registration without bound cookie fails (403).
    no_cookie_client = TestClient(app)
    assert no_cookie_client.post(
        "/admin/passkeys/register/options",
        json={"request_id": req.id},
    ).status_code == 403

    # 7. Bound session completes registration and activates Super Admin.
    opts_res = client.post(
        "/admin/passkeys/register/options",
        json={"request_id": req.id},
    )
    assert opts_res.status_code == 200
    assert opts_res.json()["public_key"]["authenticatorSelection"]["userVerification"] == "required"

    _mock_webauthn_verify_reg(monkeypatch, cred_id="sa-key-1", sign_count=1)
    ver_res = client.post(
        "/admin/passkeys/register/verify",
        json={
            "request_id": req.id,
            "challenge_id": opts_res.json()["challenge_id"],
            "credential": {"id": "sa-key-1", "response": {"transports": ["internal"]}},
            "credential_name": "MacBook Touch ID",
        },
    )
    assert ver_res.status_code == 200
    assert ver_res.json()["account_activated"] is True
    assert ver_res.json()["status"] == "CONSUMED"

    db.refresh(sa)
    assert sa.is_active is True
    assert sa.account_status == "active"

    # 8. Regular Admin passkey login (no email or password required for discoverable passkey).
    login_opts = client.post("/admin/auth/login/options", json={})
    assert login_opts.status_code == 200
    assert login_opts.json()["public_key"]["userVerification"] == "required"

    monkeypatch.setattr(passkey_service, "verify_authentication", lambda **kw: (2, False))
    login_res = client.post(
        "/admin/auth/login/verify",
        json={"challenge_id": login_opts.json()["challenge_id"], "credential": {"id": "sa-key-1"}},
    )
    assert login_res.status_code == 200
    sa_access = login_res.json()["access_token"]
    sa_headers = {"Authorization": f"Bearer {sa_access}"}

    # Profile warns Super Admin with only 1 passkey to add a backup.
    me = client.get("/admin/auth/me", headers=sa_headers)
    assert me.status_code == 200
    assert me.json()["requires_backup_passkey"] is True
    assert me.json()["auth_method"] == "passkey"

    # 9. Add New Passkey requires fresh step-up verification.
    assert client.post(
        "/admin/passkeys/enrollment/request",
        headers=sa_headers,
        json={"credential_name": "YubiKey 5C"},
    ).status_code == 403

    su_opts = client.post("/admin/auth/step-up/options", headers=sa_headers, json={})
    assert su_opts.status_code == 200
    su_ver = client.post(
        "/admin/auth/step-up/verify",
        headers=sa_headers,
        json={"challenge_id": su_opts.json()["challenge_id"], "credential": {"id": "sa-key-1"}},
    )
    assert su_ver.status_code == 200

    # Cannot delete the last active passkey!
    assert client.delete("/admin/passkeys/sa-key-1", headers=sa_headers).status_code == 409

    # Request 2nd passkey -> email goes ONLY to ADMIN_VERIFICATION_EMAIL_ID.
    add_res = client.post(
        "/admin/passkeys/enrollment/request",
        headers=sa_headers,
        json={"credential_name": "YubiKey 5C"},
    )
    assert add_res.status_code == 201
    add_req_id = add_res.json()["request_id"]
    add_token = env.emails[-1]["raw_token"]
    assert env.emails[-1]["recipient"] == "security-approver@example.com"

    assert client.post(
        "/admin/verification/approve",
        json={"token": add_token, "confirm": True},
    ).status_code == 200

    add_opts = client.post(
        "/admin/passkeys/register/options",
        json={"request_id": add_req_id},
    )
    assert add_opts.status_code == 200
    _mock_webauthn_verify_reg(monkeypatch, cred_id="sa-key-2", sign_count=0)
    assert client.post(
        "/admin/passkeys/register/verify",
        json={
            "request_id": add_req_id,
            "challenge_id": add_opts.json()["challenge_id"],
            "credential": {"id": "sa-key-2", "response": {"transports": ["usb"]}},
        },
    ).status_code == 200

    # Now 2 active keys -> backup warning cleared and revoking key 1 succeeds.
    assert client.get("/admin/auth/me", headers=sa_headers).json()["requires_backup_passkey"] is False
    assert client.delete("/admin/passkeys/sa-key-1", headers=sa_headers).status_code == 200

    # Revoked passkey cannot log in.
    rev_opts = client.post("/admin/auth/login/options", json={"email": "root@example.com"})
    assert client.post(
        "/admin/auth/login/verify",
        json={"challenge_id": rev_opts.json()["challenge_id"], "credential": {"id": "sa-key-1"}},
    ).status_code == 401

    # Admin bypass via GitHub OAuth and PAT is strictly blocked.
    monkeypatch.setattr(
        auth_service,
        "validate_oauth_state",
        lambda _s: "http://localhost:5173",
    )
    monkeypatch.setattr(auth_service, "exchange_github_code", lambda _c: "gho_fake")
    monkeypatch.setattr(
        "app.services.auth_service.github_services.get_user_by_token",
        lambda _t: {"github_user_id": 777, "username": "root-admin", "email": "root@example.com"},
    )
    # Link a GitHub ID to simulate an admin trying OAuth/PAT bypass.
    sa.github_user_id = 777
    db.commit()
    with pytest.raises(PermissionError, match="passkey"):
        auth_service.complete_github_oauth(db=db, code="c", state="s")
    assert client.get("/auth/me", headers={"Authorization": "Bearer ghp_fake_pat_12345678"}).status_code == 403

    # Cache-Control: no-store enforced on versioned /api/v1/admin/* endpoints too.
    v1_me = client.get("/api/v1/admin/auth/me", headers=sa_headers)
    assert v1_me.status_code == 200
    assert "no-store" in v1_me.headers.get("cache-control", "")


def test_org_admin_creation_isolation_and_email_override_rejected(passkey_env, monkeypatch):
    env = passkey_env
    client = env.client
    db = env.db

    sa = User(
        github_user_id=None,
        username="sa-passkey",
        email="sa@example.com",
        role="admin",
        platform_role="super_admin",
        account_status="active",
        auth_policy="passkey_only",
        is_active=True,
    )
    db.add(sa)
    db.flush()
    org1 = Organization(name="Org One", slug="org-one", status="active", created_by_user_id=sa.id)
    org2 = Organization(name="Org Two", slug="org-two", status="active", created_by_user_id=sa.id)
    db.add_all([org1, org2])
    db.commit()

    sa_token, _ = auth_service.create_session_tokens(
        db=db, user=sa, auth_method="passkey", user_verified=True
    )
    sa_hdr = {"Authorization": f"Bearer {sa_token}"}

    # Attempt to override verification email recipient MUST fail (422 extra="forbid").
    override = client.post(
        "/admin/users",
        headers=sa_hdr,
        json={
            "email": "oa@example.com",
            "organization_id": org1.id,
            "verification_email": "attacker@evil.com",
        },
    )
    assert override.status_code == 422

    # Non-passkey Super Admin token MUST be rejected on POST /admin/users.
    oauth_sa_token = auth_service.create_access_token(sa, auth_method="github_oauth", user_verified=False)
    assert client.post(
        "/admin/users",
        headers={"Authorization": f"Bearer {oauth_sa_token}"},
        json={"email": "oa@example.com", "organization_id": org1.id},
    ).status_code == 403

    # Valid creation request succeeds, keeping Org Admin suspended until approval + passkey.
    res = client.post(
        "/admin/users",
        headers=sa_hdr,
        json={"email": "oa@example.com", "organization_id": org1.id},
    )
    assert res.status_code == 201
    body = res.json()
    assert env.emails[-1]["recipient"] == "security-approver@example.com"

    # Bind + approve + register
    client.post(
        "/admin/passkeys/enrollment/bind",
        json={"enrollment_secret": body["enrollment_handoff_code"]},
    )
    client.post(
        "/admin/verification/approve",
        json={"token": env.emails[-1]["raw_token"], "confirm": True},
    )
    opts = client.post("/admin/passkeys/register/options", json={"request_id": body["request_id"]})
    _mock_webauthn_verify_reg(monkeypatch, cred_id="oa-key-1")
    assert client.post(
        "/admin/passkeys/register/verify",
        json={
            "request_id": body["request_id"],
            "challenge_id": opts.json()["challenge_id"],
            "credential": {"id": "oa-key-1"},
        },
    ).status_code == 200

    oa = db.get(User, body["user_id"])
    assert oa.platform_role == "user"
    assert oa.is_active is True
    m1 = db.scalar(select(OrganizationMember).where(OrganizationMember.organization_id == org1.id, OrganizationMember.user_id == oa.id))
    assert m1 is not None and m1.role == "org_admin" and m1.status == "active"

    # Org Admin can inspect Org 1 audit logs with passkey session, NOT Org 2, NOT /admin/users.
    oa_tok, _ = auth_service.create_session_tokens(
        db=db, user=oa, auth_method="passkey", user_verified=True
    )
    oa_hdr = {"Authorization": f"Bearer {oa_tok}"}
    assert client.get(f"/organizations/{org1.id}/audit-logs", headers=oa_hdr).status_code == 200
    assert client.get(f"/organizations/{org2.id}/audit-logs", headers=oa_hdr).status_code in (403, 404)
    assert client.get("/admin/users", headers=oa_hdr).status_code == 403


def test_expired_token_clone_detection_challenge_replay_and_recovery(passkey_env, monkeypatch):
    env = passkey_env
    client = env.client
    db = env.db

    sa, req, _secret = admin_auth_service.create_super_admin_bootstrap(db, email="sec@example.com")
    token = env.emails[-1]["raw_token"]
    req.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()

    # Expired approval token rejected with 410.
    assert client.post(
        "/admin/verification/approve",
        json={"token": token, "confirm": True},
    ).status_code == 410

    # Seed active passkey to test replay & sign_count clone detection.
    sa.is_active = True
    sa.account_status = "active"
    cred = PasskeyCredential(
        user_id=sa.id,
        credential_id="Y2xvbmUta2V5LTEyMzQ",
        public_key=b"pk",
        sign_count=10,
        credential_name="Hardware Key",
        transports=["usb"],
    )
    db.add(cred)
    db.commit()

    # Single-use challenge replay rejected.
    opts = client.post("/admin/auth/login/options", json={"email": "sec@example.com"})
    cid = opts.json()["challenge_id"]
    monkeypatch.setattr(
        "app.services.passkey_service.verify_authentication_response",
        lambda **kw: (_ for _ in ()).throw(ValueError("bad signature")),
    )
    assert client.post(
        "/admin/auth/login/verify",
        json={"challenge_id": cid, "credential": {"id": "Y2xvbmUta2V5LTEyMzQ"}},
    ).status_code == 401
    # Replay of same challenge fails because GETDEL consumed it.
    assert client.post(
        "/admin/auth/login/verify",
        json={"challenge_id": cid, "credential": {"id": "Y2xvbmUta2V5LTEyMzQ"}},
    ).status_code == 401

    # Clone detection returns 409 and records audit alert.
    opts2 = client.post("/admin/auth/login/options", json={"email": "sec@example.com"})
    monkeypatch.setattr(
        passkey_service,
        "verify_authentication",
        lambda **kw: (_ for _ in ()).throw(PasskeyCloneDetectedError("Sign count did not advance")),
    )
    assert client.post(
        "/admin/auth/login/verify",
        json={"challenge_id": opts2.json()["challenge_id"], "credential": {"id": "Y2xvbmUta2V5LTEyMzQ"}},
    ).status_code == 409
    assert db.scalar(select(AuditLog).where(AuditLog.action == "admin.auth.clone_detected")) is not None

    # Public recovery request returns identical 202 for existing and non-existing emails (anti-enum).
    r1 = client.post("/admin/auth/recovery/request", json={"email": "sec@example.com", "reason": "lost key"})
    r2 = client.post("/admin/auth/recovery/request", json={"email": "nobody@example.com"})
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json() == r2.json()

    # Operator-assisted CLI recovery revokes all sessions and passkeys.
    auth_service.create_session_tokens(db=db, user=sa, auth_method="passkey", user_verified=True)
    _u, rec_req, rec_secret = admin_auth_service.initiate_recovery_cli(
        db, email="sec@example.com", revoke_all_keys=True
    )
    db.refresh(sa)
    db.refresh(cred)
    assert sa.account_status == "recovery_required"
    assert cred.revoked_at is not None
    assert db.query(AuthSession).filter(AuthSession.user_id == sa.id, AuthSession.revoked_at.is_(None)).count() == 0
    assert rec_req.request_type == "ACCOUNT_RECOVERY"
    assert rec_secret


def test_alembic_migration_upgrade_downgrade_cycle(tmp_path):
    import importlib.util
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import Column, DateTime, ForeignKey, Integer, MetaData, String, Table, inspect

    cfg = Config("alembic.ini")
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["9c5e7a2b3d60"]
    rev = script.get_revision("9c5e7a2b3d60")
    assert rev is not None and rev.down_revision == "8b4d6f1a2c50"

    # Build minimal pre-9c5e7a2b3d60 schema representing head 8b4d6f1a2c50 on SQLite.
    db_file = tmp_path / "mig_test.db"
    eng = create_engine(f"sqlite:///{db_file}")
    pre_meta = MetaData()
    Table(
        "users",
        pre_meta,
        Column("id", Integer, primary_key=True),
        Column("github_user_id", Integer, unique=True, nullable=False),
        Column("email", String(255), nullable=True),
        Column("platform_role", String(20), nullable=False, server_default="user"),
    )
    Table("organizations", pre_meta, Column("id", Integer, primary_key=True))
    Table(
        "auth_sessions",
        pre_meta,
        Column("id", Integer, primary_key=True),
        Column("user_id", Integer, ForeignKey("users.id"), nullable=False),
    )
    Table(
        "audit_logs",
        pre_meta,
        Column("id", Integer, primary_key=True),
        Column("action", String(100), nullable=False),
    )
    pre_meta.create_all(eng)

    mig_path = Path("migrations/versions/9c5e7a2b3d60_add_admin_passkeys_and_verification.py")
    spec = importlib.util.spec_from_file_location("mig_9c5e7a2b3d60", mig_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with eng.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()

    insp = inspect(eng)
    assert {"passkey_credentials", "admin_verification_requests"}.issubset(set(insp.get_table_names()))
    user_cols = {c["name"]: c for c in insp.get_columns("users")}
    assert user_cols["github_user_id"]["nullable"] is True
    assert {"account_status", "auth_policy"}.issubset(user_cols.keys())

    with eng.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.downgrade()

    tables_after = set(inspect(eng).get_table_names())
    assert "passkey_credentials" not in tables_after
    assert "admin_verification_requests" not in tables_after
    eng.dispose()
