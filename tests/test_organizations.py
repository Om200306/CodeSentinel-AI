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
    OrganizationMember,
    Repository,
    RepositoryMember,
    User,
)
from app.services.auth_service import auth_service


@pytest.fixture
def org_client_db(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "GITHUB_TOKEN_ENCRYPTION_KEY", "test-encryption-secret-seed-32chars")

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


def test_super_admin_organization_crud_validation_and_audit(org_client_db):
    client, db = org_client_db

    super_admin = User(
        github_user_id=1,
        username="sa",
        role="admin",
        platform_role="super_admin",
        is_active=True,
    )
    regular = User(
        github_user_id=2,
        username="alice",
        role="developer",
        platform_role="user",
        is_active=True,
    )
    db.add_all([super_admin, regular])
    db.commit()

    sa_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(super_admin)}"}
    reg_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(regular)}"}

    # Regular user cannot create/list/update/suspend organizations
    assert (
        client.post(
            "/api/v1/admin/organizations",
            headers=reg_hdr,
            json={"name": "Acme Corp", "slug": "acme-corp"},
        ).status_code
        == 403
    )
    assert client.get("/api/v1/admin/organizations", headers=reg_hdr).status_code == 403

    # Reserved or invalid slug rejected with 422
    assert (
        client.post(
            "/api/v1/admin/organizations",
            headers=sa_hdr,
            json={"name": "Admin Org", "slug": "admin"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/admin/organizations",
            headers=sa_hdr,
            json={"name": "Bad Slug", "slug": "bad--slug"},
        ).status_code
        == 422
    )

    # Create org -> 201 + audit log
    create_resp = client.post(
        "/api/v1/admin/organizations",
        headers=sa_hdr,
        json={"name": "Acme Corp", "slug": "acme-corp", "settings": {"max_concurrent_jobs": 5}},
    )
    assert create_resp.status_code == 201
    org_data = create_resp.json()
    org_id = org_data["id"]
    assert org_data["status"] == "active"
    assert org_data["slug"] == "acme-corp"

    # Duplicate slug -> 409
    assert (
        client.post(
            "/api/v1/admin/organizations",
            headers=sa_hdr,
            json={"name": "Acme Duplicate", "slug": "acme-corp"},
        ).status_code
        == 409
    )

    # Super Admin lists & searches orgs
    list_resp = client.get(
        "/api/v1/admin/organizations",
        params={"q": "acme", "status": "active"},
        headers=sa_hdr,
    )
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1

    # Update org name
    upd_resp = client.patch(
        f"/api/v1/admin/organizations/{org_id}",
        headers=sa_hdr,
        json={"name": "Acme Engineering"},
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["name"] == "Acme Engineering"

    # Suspend and re-activate
    susp_resp = client.patch(
        f"/api/v1/admin/organizations/{org_id}/status",
        headers=sa_hdr,
        json={"status": "suspended"},
    )
    assert susp_resp.status_code == 200
    assert susp_resp.json()["status"] == "suspended"

    act_resp = client.patch(
        f"/api/v1/admin/organizations/{org_id}/status",
        headers=sa_hdr,
        json={"status": "active"},
    )
    assert act_resp.status_code == 200
    assert act_resp.json()["status"] == "active"

    actions = [row.action for row in db.query(AuditLog).order_by(AuditLog.id.asc()).all()]
    assert actions == ["org.created", "org.updated", "org.status_changed", "org.status_changed"]


def test_organization_member_isolation_and_suspension_blocking(org_client_db):
    client, db = org_client_db

    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    alice = User(github_user_id=10, username="alice", platform_role="user")
    bob = User(github_user_id=20, username="bob", platform_role="user")
    db.add_all([sa, alice, bob])
    db.commit()

    sa_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(sa)}"}
    alice_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(alice)}"}
    bob_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(bob)}"}

    org_a_id = client.post(
        "/api/v1/admin/organizations",
        headers=sa_hdr,
        json={"name": "Org A", "slug": "org-a"},
    ).json()["id"]
    org_b_id = client.post(
        "/api/v1/admin/organizations",
        headers=sa_hdr,
        json={"name": "Org B", "slug": "org-b"},
    ).json()["id"]

    # Alice belongs to Org A; Bob belongs to Org B
    db.add_all([
        OrganizationMember(organization_id=org_a_id, user_id=alice.id, role="member"),
        OrganizationMember(organization_id=org_b_id, user_id=bob.id, role="member"),
    ])
    db.flush()

    repo_a1 = Repository(
        organization_id=org_a_id,
        owner_user_id=alice.id,
        github_repo_id=101,
        name="a1",
        full_name="org-a/a1",
        html_url="https://github.com/org-a/a1",
    )
    repo_a2 = Repository(
        organization_id=org_a_id,
        owner_user_id=alice.id,
        github_repo_id=102,
        name="a2",
        full_name="org-a/a2",
        html_url="https://github.com/org-a/a2",
    )
    db.add_all([repo_a1, repo_a2])
    db.flush()

    # Alice only has explicit repo membership on a1 (not a2!)
    db.add(
        RepositoryMember(
            organization_id=org_a_id,
            repository_id=repo_a1.id,
            user_id=alice.id,
            role="owner",
        )
    )
    db.commit()

    # Alice lists only Org A; Bob lists only Org B
    alice_orgs = client.get("/api/v1/organizations", headers=alice_hdr)
    assert alice_orgs.status_code == 200
    assert [item["slug"] for item in alice_orgs.json()["items"]] == ["org-a"]
    assert alice_orgs.json()["items"][0]["accessible_repository_count"] == 1

    # Alice accesses Org A details, members, and ONLY repo a1 (not a2)
    assert client.get(f"/api/v1/organizations/{org_a_id}", headers=alice_hdr).status_code == 200
    members_resp = client.get(f"/api/v1/organizations/{org_a_id}/members", headers=alice_hdr)
    assert members_resp.status_code == 200
    assert [m["username"] for m in members_resp.json()["items"]] == ["alice"]

    repos_resp = client.get(f"/api/v1/organizations/{org_a_id}/repositories", headers=alice_hdr)
    assert repos_resp.status_code == 200
    assert [r["full_name"] for r in repos_resp.json()["items"]] == ["org-a/a1"]

    # Cross-org isolation: Alice cannot access Org B; Super Admin without membership gets 404
    assert client.get(f"/api/v1/organizations/{org_b_id}", headers=alice_hdr).status_code == 404
    assert (
        client.get(f"/api/v1/organizations/{org_b_id}/members", headers=alice_hdr).status_code
        == 404
    )
    assert (
        client.get(f"/api/v1/organizations/{org_b_id}/repositories", headers=alice_hdr).status_code
        == 404
    )
    assert client.get(f"/api/v1/organizations/{org_a_id}", headers=sa_hdr).status_code == 404

    # Suspending Org A blocks Alice (403) and hides it from /organizations
    assert (
        client.patch(
            f"/api/v1/admin/organizations/{org_a_id}/status",
            headers=sa_hdr,
            json={"status": "suspended"},
        ).status_code
        == 200
    )
    assert client.get(f"/api/v1/organizations/{org_a_id}", headers=alice_hdr).status_code == 403
    assert client.get("/api/v1/organizations", headers=alice_hdr).json()["total"] == 0
    # Bob still has Org B unaffected
    assert client.get(f"/api/v1/organizations/{org_b_id}", headers=bob_hdr).status_code == 200
