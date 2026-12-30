import pytest
from fastapi.testclient import TestClient
from redis.exceptions import RedisError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import AuthSession, OrganizationMember, RepositoryMember, User
from app.services.auth_service import auth_service
from app.services.repository_service import repository_service


@pytest.fixture
def phase3_client_db(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "GITHUB_TOKEN_ENCRYPTION_KEY", "test-encryption-secret-seed-32chars")
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_USERNAMES", "")
    monkeypatch.setattr(settings, "BOOTSTRAP_SUPER_ADMIN_GITHUB_IDS", "")
    monkeypatch.setattr(settings, "ALLOW_GITHUB_PAT_BEARER", False)

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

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
            yield client, db
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_default_registration_assigns_user_platform_role_and_hardened_bootstrap(
    phase3_client_db, monkeypatch
):
    _client, db = phase3_client_db

    # 1. Normal user defaults to platform_role="user" with zero org/repo memberships
    regular = repository_service.register_user_from_identity(
        db=db,
        github_user_id=5001,
        username="regular_user",
        email="regular@example.com",
        email_verified=True,
    )
    assert regular.platform_role == "user"
    assert regular.email_verified is True
    assert db.query(OrganizationMember).filter_by(user_id=regular.id).count() == 0
    assert db.query(RepositoryMember).filter_by(user_id=regular.id).count() == 0

    # 2. In production, BOOTSTRAP_ADMIN_USERNAMES is ignored (handle-rename safety),
    #    while immutable BOOTSTRAP_SUPER_ADMIN_GITHUB_IDS promotes matching ID.
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_USERNAMES", "spoofed_admin")
    monkeypatch.setattr(settings, "BOOTSTRAP_SUPER_ADMIN_GITHUB_IDS", "90001")

    non_admin = repository_service.register_user_from_identity(
        db=db,
        github_user_id=5002,
        username="spoofed_admin",
    )
    assert non_admin.platform_role == "user"

    boot_admin = repository_service.register_user_from_identity(
        db=db,
        github_user_id=90001,
        username="real_root",
    )
    assert boot_admin.platform_role == "super_admin"


def test_pat_bearer_is_disabled_by_default(phase3_client_db):
    client, _db = phase3_client_db
    resp = client.get("/auth/me", headers={"Authorization": "Bearer ghp_fake_pat_token_123456789"})
    assert resp.status_code == 401


def test_super_admin_guard_platform_role_management_and_session_revocation(phase3_client_db):
    client, db = phase3_client_db

    super_admin = User(
        github_user_id=1,
        username="sa1",
        role="admin",
        platform_role="super_admin",
        is_active=True,
    )
    # User with legacy role='admin' but platform_role='user' must still be denied /admin/*
    legacy_only_admin = User(
        github_user_id=2,
        username="legacy_admin",
        role="admin",
        platform_role="user",
        is_active=True,
    )
    regular = User(
        github_user_id=3,
        username="dev_user",
        role="developer",
        platform_role="user",
        is_active=True,
    )
    db.add_all([super_admin, legacy_only_admin, regular])
    db.commit()

    sa_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(super_admin)}"}
    legacy_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(legacy_only_admin)}"}
    reg_access, _reg_refresh = auth_service.create_session_tokens(db=db, user=regular)
    reg_hdr = {"Authorization": f"Bearer {reg_access}"}

    # /auth/me exposes platform_role
    me_sa = client.get("/auth/me", headers=sa_hdr)
    assert me_sa.status_code == 200
    assert me_sa.json()["platform_role"] == "super_admin"

    # Legacy role="admin" without platform_role="super_admin" is rejected (403)
    assert client.get("/admin/users", headers=legacy_hdr).status_code == 403
    assert client.get("/admin/users", headers=reg_hdr).status_code == 403

    # Filter /admin/users by platform_role
    filtered = client.get("/admin/users", params={"platform_role": "super_admin"}, headers=sa_hdr)
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["username"] == "sa1"

    # Cannot self-demote or demote last active Super Admin
    assert (
        client.patch(
            f"/admin/users/{super_admin.id}/platform-role",
            headers=sa_hdr,
            json={"platform_role": "user"},
        ).status_code
        == 409
    )

    # Direct unapproved promotion regular user -> super_admin is blocked (403)
    prom = client.patch(
        f"/admin/users/{regular.id}/platform-role",
        headers=sa_hdr,
        json={"platform_role": "super_admin"},
    )
    assert prom.status_code == 403

    # Existing secondary Super Admin can still be demoted -> user, revoking active sessions
    second_sa = User(
        github_user_id=99,
        username="sa2",
        role="admin",
        platform_role="super_admin",
        is_active=True,
    )
    db.add(second_sa)
    db.commit()
    auth_service.create_session_tokens(db=db, user=second_sa)
    dem = client.patch(
        f"/admin/users/{second_sa.id}/platform-role",
        headers=sa_hdr,
        json={"platform_role": "user"},
    )
    assert dem.status_code == 200
    assert dem.json()["platform_role"] == "user"
    assert (
        db.query(AuthSession)
        .filter(AuthSession.user_id == second_sa.id, AuthSession.revoked_at.is_(None))
        .count()
        == 0
    )


def test_revocation_check_fails_closed_in_production_when_redis_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "APP_ENV", "production")
    monkeypatch.setattr(
        "app.services.auth_service.get_redis_client",
        lambda: (_ for _ in ()).throw(RedisError("redis down")),
    )
    assert auth_service.is_jti_revoked("some-jti") is True

    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "AUTH_REVOCATION_FAIL_CLOSED", False)
    assert auth_service.is_jti_revoked("some-jti") is False
