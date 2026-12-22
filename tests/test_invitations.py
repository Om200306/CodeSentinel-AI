from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import (
    AuditLog,
    Invitation,
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    User,
)
from app.services.auth_service import auth_service
from app.services.email_service import email_service
from app.services.invitation_service import hash_invitation_token


@pytest.fixture
def invite_client_db(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "GITHUB_TOKEN_ENCRYPTION_KEY", "test-encryption-secret-seed-32chars")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:5173")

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


def _extract_token(invite_url: str) -> str:
    parsed = urlparse(invite_url)
    return parse_qs(parsed.query)["token"][0]


def _seed_org_and_repo(db):
    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    owner = User(github_user_id=10, username="alice_owner", platform_role="user")
    dev_user = User(
        github_user_id=20,
        username="bob_dev",
        email="bob@example.com",
        email_verified=True,
        platform_role="user",
    )
    unverified_user = User(
        github_user_id=30,
        username="carol",
        email="carol@example.com",
        email_verified=False,
        platform_role="user",
    )
    db.add_all([sa, owner, dev_user, unverified_user])
    db.flush()

    org = Organization(name="Acme", slug="acme", created_by_user_id=sa.id)
    db.add(org)
    db.flush()

    db.add(OrganizationMember(organization_id=org.id, user_id=owner.id, role="member"))
    db.flush()

    repo = Repository(
        organization_id=org.id,
        owner_user_id=owner.id,
        github_repo_id=9001,
        name="backend",
        full_name="acme/backend",
        html_url="https://github.com/acme/backend",
    )
    db.add(repo)
    db.flush()

    db.add(
        RepositoryMember(
            organization_id=org.id,
            repository_id=repo.id,
            user_id=owner.id,
            role="owner",
        )
    )
    db.commit()
    return owner, dev_user, unverified_user, org, repo


def test_github_username_invitation_lifecycle_and_single_use_security(invite_client_db):
    client, db = invite_client_db
    owner, bob, carol, org, repo = _seed_org_and_repo(db)

    owner_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(owner)}"}
    bob_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(bob)}"}
    carol_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(carol)}"}

    # Cannot invite with 'owner' role (422)
    assert (
        client.post(
            f"/api/v1/repositories/{repo.id}/members/invitations",
            headers=owner_hdr,
            json={"role": "owner", "github_username": "bob_dev"},
        ).status_code
        == 422
    )

    # Owner creates invitation for bob_dev as developer
    inv_resp = client.post(
        f"/api/v1/repositories/{repo.id}/members/invitations",
        headers=owner_hdr,
        json={"role": "developer", "github_username": "bob_dev"},
    )
    assert inv_resp.status_code == 201
    inv_body = inv_resp.json()
    raw_token = _extract_token(inv_body["invitation_url"])

    # Raw token is hashed in DB, never stored in plaintext
    inv_row = db.get(Invitation, inv_body["id"])
    assert inv_row.token_hash == hash_invitation_token(raw_token)
    assert raw_token not in inv_row.token_hash

    # Duplicate pending invite is rejected (409)
    assert (
        client.post(
            f"/api/v1/repositories/{repo.id}/members/invitations",
            headers=owner_hdr,
            json={"role": "viewer", "github_username": "BOB_DEV"},
        ).status_code
        == 409
    )

    # Wrong user (carol) sees can_accept=False and cannot accept (403); token stays pending!
    carol_prev = client.get(f"/api/v1/invitations/{raw_token}", headers=carol_hdr)
    assert carol_prev.status_code == 200
    assert carol_prev.json()["can_accept"] is False
    assert (
        client.post(f"/api/v1/invitations/{raw_token}/accept", headers=carol_hdr).status_code
        == 403
    )

    # Intended recipient (bob) sees it in /invitations/pending and accepts via token
    pending_resp = client.get("/api/v1/invitations/pending", headers=bob_hdr)
    assert pending_resp.status_code == 200
    assert len(pending_resp.json()) == 1

    accept_resp = client.post(f"/api/v1/invitations/{raw_token}/accept", headers=bob_hdr)
    assert accept_resp.status_code == 200
    assert accept_resp.json()["accepted"] is True
    assert accept_resp.json()["role"] == "developer"

    # Reusing accepted token is rejected (409)
    assert (
        client.post(f"/api/v1/invitations/{raw_token}/accept", headers=bob_hdr).status_code
        == 409
    )

    # Bob now has both OrganizationMember and RepositoryMember(developer)
    assert (
        db.query(OrganizationMember).filter_by(organization_id=org.id, user_id=bob.id).count()
        == 1
    )
    bob_rm = db.query(RepositoryMember).filter_by(repository_id=repo.id, user_id=bob.id).one()
    assert bob_rm.role == "developer"

    # Bob (developer) cannot invite others (403)
    assert (
        client.post(
            f"/api/v1/repositories/{repo.id}/members/invitations",
            headers=bob_hdr,
            json={"role": "viewer", "github_username": "carol"},
        ).status_code
        == 403
    )


def test_email_invitation_requires_verified_email_and_supports_resend_cancel_expiry(
    invite_client_db, monkeypatch
):
    client, db = invite_client_db
    owner, _bob, carol, _org, repo = _seed_org_and_repo(db)

    sent_emails: list[dict] = []
    monkeypatch.setattr(
        email_service,
        "send_invitation_email",
        lambda **kw: (sent_emails.append(kw) or True),
    )

    owner_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(owner)}"}
    carol_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(carol)}"}

    # Owner invites carol@example.com as viewer
    res = client.post(
        f"/api/v1/repositories/{repo.id}/members/invitations",
        headers=owner_hdr,
        json={"role": "viewer", "email": "carol@example.com"},
    )
    assert res.status_code == 201
    assert res.json()["email_dispatched"] is True
    assert len(sent_emails) == 1
    inv_id = res.json()["id"]
    token1 = _extract_token(res.json()["invitation_url"])

    # Unverified email on Carol's account blocks acceptance (403)
    assert (
        client.post(f"/api/v1/invitations/{token1}/accept", headers=carol_hdr).status_code
        == 403
    )

    # Resend rotates token hash (invalidating token1) and dispatches a new email
    resend_res = client.post(
        f"/api/v1/repositories/{repo.id}/invitations/{inv_id}/resend",
        headers=owner_hdr,
    )
    assert resend_res.status_code == 200
    token2 = _extract_token(resend_res.json()["invitation_url"])
    assert token2 != token1
    assert len(sent_emails) == 2

    # Old token1 is no longer valid (404)
    assert (
        client.post(f"/api/v1/invitations/{token1}/accept", headers=carol_hdr).status_code
        == 404
    )

    # Once Carol's email is verified, she can accept token2
    carol.email_verified = True
    db.commit()
    acc_res = client.post(f"/api/v1/invitations/{token2}/accept", headers=carol_hdr)
    assert acc_res.status_code == 200
    assert acc_res.json()["role"] == "viewer"

    # Expired & cancelled invitations cannot be accepted
    inv_exp = client.post(
        f"/api/v1/repositories/{repo.id}/members/invitations",
        headers=owner_hdr,
        json={"role": "viewer", "github_username": "future_user"},
    ).json()
    exp_token = _extract_token(inv_exp["invitation_url"])
    exp_row = db.get(Invitation, inv_exp["id"])
    exp_row.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    db.commit()

    future_user = User(github_user_id=99, username="future_user", platform_role="user")
    db.add(future_user)
    db.commit()
    future_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(future_user)}"}
    assert (
        client.post(f"/api/v1/invitations/{exp_token}/accept", headers=future_hdr).status_code
        == 409
    )

    # Cancel a fresh pending invite
    inv_cancel = client.post(
        f"/api/v1/repositories/{repo.id}/members/invitations",
        headers=owner_hdr,
        json={"role": "developer", "github_username": "future_user"},
    ).json()
    cancel_token = _extract_token(inv_cancel["invitation_url"])
    cancel_res = client.post(
        f"/api/v1/repositories/{repo.id}/invitations/{inv_cancel['id']}/cancel",
        headers=owner_hdr,
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"
    assert (
        client.post(f"/api/v1/invitations/{cancel_token}/accept", headers=future_hdr).status_code
        == 409
    )

    audit_actions = [row.action for row in db.query(AuditLog).order_by(AuditLog.id.asc()).all()]
    assert "invitation.created" in audit_actions
    assert "invitation.resent" in audit_actions
    assert "invitation.accepted" in audit_actions
    assert "invitation.cancelled" in audit_actions
