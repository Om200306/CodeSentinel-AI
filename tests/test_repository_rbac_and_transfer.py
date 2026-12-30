import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import AuditLog, BackgroundJob, OrganizationMember, Repository, RepositoryMember, User
from app.services.auth_service import auth_service
from app.services.github_service import github_services


@pytest.fixture
def repo_rbac_client_db(monkeypatch):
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


def test_connect_repository_assign_owner_settings_and_members(repo_rbac_client_db, monkeypatch):
    client, db = repo_rbac_client_db

    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    alice = User(github_user_id=10, username="alice", platform_role="user")
    bob = User(github_user_id=20, username="bob", platform_role="user")
    viewer = User(github_user_id=30, username="view1", platform_role="user")
    outsider = User(github_user_id=40, username="outsider", platform_role="user")
    db.add_all([sa, alice, bob, viewer, outsider])
    db.commit()

    sa_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(sa)}"}
    alice_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(alice)}"}
    bob_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(bob)}"}
    viewer_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(viewer)}"}
    outsider_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(outsider)}"}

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

    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 7001,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
            "private": True,
        },
    )

    # Regular user cannot connect repository via /organizations/{org_id}/repositories
    assert (
        client.post(
            f"/api/v1/organizations/{org_a_id}/repositories",
            headers=alice_hdr,
            json={"owner": "acme", "repo_name": "core"},
        ).status_code
        == 403
    )

    # Super Admin must specify initial owner when using /admin/organizations/{org_id}/repositories
    assert (
        client.post(
            f"/api/v1/admin/organizations/{org_a_id}/repositories",
            headers=sa_hdr,
            json={"owner": "acme", "repo_name": "core"},
        ).status_code
        == 422
    )

    # Connect repo to Org A with Alice as initial owner
    conn_resp = client.post(
        f"/api/v1/admin/organizations/{org_a_id}/repositories",
        headers=sa_hdr,
        json={
            "owner": "acme",
            "repo_name": "core",
            "initial_owner_user_id": alice.id,
        },
    )
    assert conn_resp.status_code == 201
    repo_id = conn_resp.json()["id"]
    assert conn_resp.json()["owner_user_id"] == alice.id
    assert conn_resp.json()["is_private"] is True

    # Connecting same GitHub repo to Org B is rejected (409)
    assert (
        client.post(
            f"/api/v1/admin/organizations/{org_b_id}/repositories",
            headers=sa_hdr,
            json={
                "owner": "acme",
                "repo_name": "core",
                "initial_owner_user_id": bob.id,
            },
        ).status_code
        == 409
    )

    # Add Bob (developer) and viewer to Org A + repo
    db.add_all([
        OrganizationMember(organization_id=org_a_id, user_id=bob.id, role="member"),
        OrganizationMember(organization_id=org_a_id, user_id=viewer.id, role="member"),
        RepositoryMember(
            organization_id=org_a_id,
            repository_id=repo_id,
            user_id=bob.id,
            role="developer",
        ),
        RepositoryMember(
            organization_id=org_a_id,
            repository_id=repo_id,
            user_id=viewer.id,
            role="viewer",
        ),
    ])
    db.commit()

    # Outsider cannot read repository
    assert client.get(f"/api/v1/repositories/{repo_id}", headers=outsider_hdr).status_code == 404

    # Super Admin without repo membership also cannot read private repo details directly
    assert client.get(f"/api/v1/repositories/{repo_id}", headers=sa_hdr).status_code == 404

    # Accessible repositories reflect distinct roles
    alice_list = client.get("/api/v1/repositories", headers=alice_hdr).json()["items"]
    assert len(alice_list) == 1 and alice_list[0]["my_role"] == "owner"
    bob_list = client.get("/api/v1/repositories", headers=bob_hdr).json()["items"]
    assert len(bob_list) == 1 and bob_list[0]["my_role"] == "developer"

    # Viewer cannot list repo members (403); Developer & Owner can (200)
    assert (
        client.get(f"/api/v1/repositories/{repo_id}/members", headers=viewer_hdr).status_code
        == 403
    )
    members_resp = client.get(f"/api/v1/repositories/{repo_id}/members", headers=bob_hdr)
    assert members_resp.status_code == 200
    assert members_resp.json()["total"] == 3

    # Developer cannot update repo settings or member roles (403)
    assert (
        client.patch(
            f"/api/v1/repositories/{repo_id}/settings",
            headers=bob_hdr,
            json={"memory_enabled": False},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/repositories/{repo_id}/members/{viewer.id}",
            headers=bob_hdr,
            json={"role": "developer"},
        ).status_code
        == 403
    )

    # Owner updates settings and member roles, cannot remove self (owner)
    sett_resp = client.patch(
        f"/api/v1/repositories/{repo_id}/settings",
        headers=alice_hdr,
        json={"memory_enabled": False, "allow_developer_pr_publish": True},
    )
    assert sett_resp.status_code == 200
    assert sett_resp.json()["memory_enabled"] is False
    assert sett_resp.json()["settings"]["allow_developer_pr_publish"] is True

    role_upd = client.patch(
        f"/api/v1/repositories/{repo_id}/members/{viewer.id}",
        headers=alice_hdr,
        json={"role": "developer"},
    )
    assert role_upd.status_code == 200
    assert role_upd.json()["role"] == "developer"

    assert (
        client.delete(
            f"/api/v1/repositories/{repo_id}/members/{alice.id}",
            headers=alice_hdr,
        ).status_code
        == 409
    )

    # Owner removes viewer
    rem_resp = client.delete(
        f"/api/v1/repositories/{repo_id}/members/{viewer.id}",
        headers=alice_hdr,
    )
    assert rem_resp.status_code == 200
    assert rem_resp.json()["removed"] is True


def test_atomic_ownership_transfer_and_cross_org_guards(repo_rbac_client_db, monkeypatch):
    client, db = repo_rbac_client_db

    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    alice = User(github_user_id=10, username="alice", platform_role="user")
    bob = User(github_user_id=20, username="bob", platform_role="user")
    org_b_user = User(github_user_id=30, username="charlie", platform_role="user")
    db.add_all([sa, alice, bob, org_b_user])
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

    db.add_all([
        OrganizationMember(organization_id=org_a_id, user_id=bob.id, role="member"),
        OrganizationMember(organization_id=org_b_id, user_id=org_b_user.id, role="member"),
    ])
    db.commit()

    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 8001,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
            "private": False,
        },
    )

    repo_id = client.post(
        f"/api/v1/admin/organizations/{org_a_id}/repositories",
        headers=sa_hdr,
        json={"owner": "org-a", "repo_name": "app", "initial_owner_user_id": alice.id},
    ).json()["id"]

    # Cross-org user cannot receive ownership (403)
    assert (
        client.post(
            f"/api/v1/repositories/{repo_id}/transfer-ownership",
            headers=alice_hdr,
            json={"new_owner_user_id": org_b_user.id, "previous_owner_new_role": "developer"},
        ).status_code
        == 403
    )

    # Non-owner (Bob) cannot initiate transfer (404 because Bob isn't a repo member yet)
    assert (
        client.post(
            f"/api/v1/repositories/{repo_id}/transfer-ownership",
            headers=bob_hdr,
            json={"new_owner_user_id": bob.id},
        ).status_code
        == 404
    )

    # Atomic transfer from Alice -> Bob (Bob wasn't even a repo member yet, only org member)
    tr_resp = client.post(
        f"/api/v1/repositories/{repo_id}/transfer-ownership",
        headers=alice_hdr,
        json={"new_owner_user_id": bob.id, "previous_owner_new_role": "viewer"},
    )
    assert tr_resp.status_code == 200
    assert tr_resp.json()["new_owner_user_id"] == bob.id
    assert tr_resp.json()["previous_owner_new_role"] == "viewer"

    # Verify DB invariants: exactly 1 owner (Bob), Alice is now viewer
    repo_row = db.get(Repository, repo_id)
    assert repo_row.owner_user_id == bob.id
    owner_rows = db.query(RepositoryMember).filter_by(repository_id=repo_id, role="owner").all()
    assert len(owner_rows) == 1 and owner_rows[0].user_id == bob.id
    alice_row = db.query(RepositoryMember).filter_by(repository_id=repo_id, user_id=alice.id).one()
    assert alice_row.role == "viewer"

    # Former owner Alice (now viewer) cannot update settings; new owner Bob can archive repo
    assert (
        client.patch(
            f"/api/v1/repositories/{repo_id}/settings",
            headers=alice_hdr,
            json={"memory_enabled": False},
        ).status_code
        == 403
    )
    arch = client.post(
        f"/api/v1/repositories/{repo_id}/archive",
        headers=bob_hdr,
        json={"reason": "EOL"},
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"

    # Cross-org owner assignment must return 404 (not 500 IntegrityError)
    cross_org_resp = client.post(
        f"/api/v1/admin/organizations/{org_b_id}/repositories/{repo_id}/assign-owner",
        headers=sa_hdr,
        json={"github_username": "bob", "previous_owner_new_role": "developer"},
    )
    assert cross_org_resp.status_code == 404
    assert "Repository not found in this organization" in cross_org_resp.json()["detail"]

    # Super Admin can reassign owner via /admin/organizations/{org_id}/repositories/{repo_id}/assign-owner
    assign_resp = client.post(
        f"/api/v1/admin/organizations/{org_a_id}/repositories/{repo_id}/assign-owner",
        headers=sa_hdr,
        json={"github_username": "alice", "previous_owner_new_role": "developer"},
    )
    assert assign_resp.status_code == 200
    assert assign_resp.json()["role"] == "owner"
    assert assign_resp.json()["user_id"] == alice.id

    audit_actions = [row.action for row in db.query(AuditLog).order_by(AuditLog.id.asc()).all()]
    assert "repo.ownership_transferred" in audit_actions
    assert "repo.archived" in audit_actions
    assert "repo.owner_assigned" in audit_actions


def test_connect_repository_without_github_token_returns_400(repo_rbac_client_db, monkeypatch):
    """Passkey admins without a GitHub token get HTTP 400 instructing them to use a GitHub App installation."""
    client, db = repo_rbac_client_db
    monkeypatch.setattr(settings, "ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK", False)

    sa = User(
        github_user_id=None,
        username="sa-passkey",
        email="sa@example.com",
        role="admin",
        platform_role="super_admin",
        auth_policy="passkey_only",
        account_status="active",
        is_active=True,
        encrypted_github_token=None,
    )
    org_admin = User(
        github_user_id=None,
        username="org-admin-passkey",
        email="orgadmin@example.com",
        role="developer",
        platform_role="user",
        auth_policy="passkey_only",
        account_status="active",
        is_active=True,
        encrypted_github_token=None,
    )
    owner = User(github_user_id=101, username="repo-owner", platform_role="user")
    db.add_all([sa, org_admin, owner])
    db.commit()

    sa_hdr = {
        "Authorization": f"Bearer {auth_service.create_access_token(sa, auth_method='passkey', user_verified=True)}"
    }
    org_admin_hdr = {
        "Authorization": f"Bearer {auth_service.create_access_token(org_admin, auth_method='passkey', user_verified=True)}"
    }

    org_id = client.post(
        "/api/v1/admin/organizations",
        headers=sa_hdr,
        json={"name": "Passkey Org", "slug": "passkey-org"},
    ).json()["id"]
    db.add(OrganizationMember(organization_id=org_id, user_id=org_admin.id, role="org_admin", status="active"))
    db.commit()

    admin_resp = client.post(
        f"/api/v1/admin/organizations/{org_id}/repositories",
        headers=sa_hdr,
        json={
            "owner": "acme",
            "repo_name": "core",
            "initial_owner_user_id": owner.id,
        },
    )
    assert admin_resp.status_code == 400
    assert "GitHub App installation" in admin_resp.json()["detail"]

    org_resp = client.post(
        f"/api/v1/organizations/{org_id}/repositories",
        headers=org_admin_hdr,
        json={
            "owner": "acme",
            "repo_name": "core",
            "initial_owner_user_id": owner.id,
        },
    )
    assert org_resp.status_code == 400
    assert "GitHub App installation" in org_resp.json()["detail"]


def test_assign_owner_adopts_legacy_repo_without_organization(repo_rbac_client_db):
    """Assigning an owner to a legacy repo (organization_id IS NULL) adopts it cleanly into the org."""
    client, db = repo_rbac_client_db

    sa = User(github_user_id=1, username="sa-adopt", platform_role="super_admin")
    legacy_owner = User(github_user_id=50, username="legacy-user", platform_role="user")
    db.add_all([sa, legacy_owner])
    db.commit()

    sa_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(sa)}"}
    org_id = client.post(
        "/api/v1/admin/organizations",
        headers=sa_hdr,
        json={"name": "Adopt Org", "slug": "adopt-org"},
    ).json()["id"]

    legacy_repo = Repository(
        user_id=legacy_owner.id,
        organization_id=None,
        owner_user_id=None,
        github_repo_id=9001,
        name="legacy-repo",
        full_name="legacy-user/legacy-repo",
        html_url="https://github.com/legacy-user/legacy-repo",
        status="active",
    )
    db.add(legacy_repo)
    db.flush()

    legacy_job = BackgroundJob(
        task_id="legacy-job-1",
        task_type="repository_review",
        status="completed",
        user_id=legacy_owner.id,
        organization_id=None,
        repository_id=legacy_repo.id,
    )
    db.add(legacy_job)
    db.commit()

    resp = client.post(
        f"/api/v1/admin/organizations/{org_id}/repositories/{legacy_repo.id}/assign-owner",
        headers=sa_hdr,
        json={"github_username": "legacy-user", "previous_owner_new_role": "developer"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["organization_id"] == org_id
    assert body["repository_id"] == legacy_repo.id
    assert body["user_id"] == legacy_owner.id
    assert body["role"] == "owner"

    db.expire_all()
    refreshed_repo = db.get(Repository, legacy_repo.id)
    assert refreshed_repo is not None
    assert refreshed_repo.organization_id == org_id
    assert refreshed_repo.owner_user_id == legacy_owner.id

    refreshed_job = db.get(BackgroundJob, legacy_job.id)
    assert refreshed_job is not None
    assert refreshed_job.organization_id == org_id

    audit = (
        db.query(AuditLog)
        .filter_by(action="repo.owner_assigned", repository_id=legacy_repo.id)
        .one()
    )
    assert audit.organization_id == org_id
    assert audit.metadata_json.get("legacy_repo_adopted") is True
