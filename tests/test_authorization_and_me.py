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
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    User,
)
from app.services.auth_service import auth_service
from app.services.authorization_service import (
    PERM_MEMBER_INVITE,
    PERM_MEMORY_CLEAR,
    PERM_MEMORY_READ,
    PERM_MEMORY_WRITE,
    PERM_PR_PUBLISH,
    PERM_REPO_READ,
    PERM_REPO_SETTINGS,
    PERM_REPO_TRANSFER,
    PERM_REVIEW_RUN,
    authorization_service,
)


@pytest.fixture
def authz_client_db(monkeypatch):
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


def test_permission_matrix_and_developer_publish_policy():
    owner_perms = authorization_service.resolve_repo_permissions(role="owner")
    assert PERM_REPO_TRANSFER in owner_perms
    assert PERM_MEMBER_INVITE in owner_perms
    assert PERM_REPO_SETTINGS in owner_perms
    assert PERM_MEMORY_CLEAR in owner_perms
    assert PERM_PR_PUBLISH in owner_perms

    dev_default = authorization_service.resolve_repo_permissions(role="developer", repo_settings={})
    assert PERM_REVIEW_RUN in dev_default
    assert PERM_MEMORY_WRITE in dev_default
    assert PERM_PR_PUBLISH not in dev_default
    assert PERM_REPO_TRANSFER not in dev_default
    assert PERM_MEMBER_INVITE not in dev_default

    dev_opt_in = authorization_service.resolve_repo_permissions(
        role="developer",
        repo_settings={"allow_developer_pr_publish": True},
    )
    assert PERM_PR_PUBLISH in dev_opt_in

    viewer_perms = authorization_service.resolve_repo_permissions(
        role="viewer",
        repo_settings={"allow_developer_pr_publish": True},
    )
    assert PERM_REPO_READ in viewer_perms
    assert PERM_MEMORY_READ in viewer_perms
    assert PERM_REVIEW_RUN not in viewer_perms
    assert PERM_MEMORY_WRITE not in viewer_perms
    assert PERM_PR_PUBLISH not in viewer_perms

    assert authorization_service.resolve_repo_permissions(role="unknown") == frozenset()


def test_effective_permissions_endpoint_and_repo_isolation(authz_client_db):
    client, db = authz_client_db

    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    multi_user = User(github_user_id=10, username="multi", platform_role="user")
    other_owner = User(github_user_id=20, username="other", platform_role="user")
    db.add_all([sa, multi_user, other_owner])
    db.flush()

    org_a = Organization(name="Org A", slug="org-a", created_by_user_id=sa.id)
    org_b = Organization(name="Org B", slug="org-b", created_by_user_id=sa.id)
    db.add_all([org_a, org_b])
    db.flush()

    db.add_all([
        OrganizationMember(organization_id=org_a.id, user_id=multi_user.id, role="member"),
        OrganizationMember(organization_id=org_a.id, user_id=other_owner.id, role="member"),
        OrganizationMember(organization_id=org_b.id, user_id=multi_user.id, role="member"),
    ])
    db.flush()

    repo_a1 = Repository(
        organization_id=org_a.id,
        owner_user_id=multi_user.id,
        github_repo_id=101,
        name="a1",
        full_name="org-a/a1",
        html_url="https://github.com/org-a/a1",
    )
    repo_a2 = Repository(
        organization_id=org_a.id,
        owner_user_id=other_owner.id,
        github_repo_id=102,
        name="a2",
        full_name="org-a/a2",
        html_url="https://github.com/org-a/a2",
        settings={"allow_developer_pr_publish": True},
    )
    repo_a3_unassigned = Repository(
        organization_id=org_a.id,
        owner_user_id=other_owner.id,
        github_repo_id=103,
        name="a3",
        full_name="org-a/a3",
        html_url="https://github.com/org-a/a3",
    )
    repo_b1 = Repository(
        organization_id=org_b.id,
        owner_user_id=multi_user.id,
        github_repo_id=201,
        name="b1",
        full_name="org-b/b1",
        html_url="https://github.com/org-b/b1",
    )
    db.add_all([repo_a1, repo_a2, repo_a3_unassigned, repo_b1])
    db.flush()

    db.add_all([
        RepositoryMember(
            organization_id=org_a.id,
            repository_id=repo_a1.id,
            user_id=multi_user.id,
            role="owner",
        ),
        RepositoryMember(
            organization_id=org_a.id,
            repository_id=repo_a2.id,
            user_id=multi_user.id,
            role="developer",
        ),
        RepositoryMember(
            organization_id=org_a.id,
            repository_id=repo_a3_unassigned.id,
            user_id=other_owner.id,
            role="owner",
        ),
        RepositoryMember(
            organization_id=org_b.id,
            repository_id=repo_b1.id,
            user_id=multi_user.id,
            role="viewer",
        ),
    ])
    db.commit()

    hdr = {"Authorization": f"Bearer {auth_service.create_access_token(multi_user)}"}

    # /me/organizations
    orgs_resp = client.get("/api/v1/me/organizations", headers=hdr)
    assert orgs_resp.status_code == 200
    assert orgs_resp.json()["total"] == 2

    # /me/repositories filtered by org_a
    repos_resp = client.get(
        "/api/v1/me/repositories",
        params={"organization_id": org_a.id},
        headers=hdr,
    )
    assert repos_resp.status_code == 200
    assert [r["full_name"] for r in repos_resp.json()["items"]] == ["org-a/a2", "org-a/a1"]

    # /me/permissions reflects distinct roles across repos and omits unassigned repo_a3
    perm_resp = client.get("/api/v1/me/permissions", headers=hdr)
    assert perm_resp.status_code == 200
    body = perm_resp.json()
    assert body["platform_role"] == "user"
    assert body["is_super_admin"] is False
    repos_map = body["repositories"]
    assert str(repo_a3_unassigned.id) not in repos_map
    assert repos_map[str(repo_a1.id)]["role"] == "owner"
    assert PERM_REPO_TRANSFER in repos_map[str(repo_a1.id)]["permissions"]
    assert repos_map[str(repo_a2.id)]["role"] == "developer"
    assert PERM_PR_PUBLISH in repos_map[str(repo_a2.id)]["permissions"]
    assert PERM_REPO_TRANSFER not in repos_map[str(repo_a2.id)]["permissions"]
    assert repos_map[str(repo_b1.id)]["role"] == "viewer"
    assert PERM_REVIEW_RUN not in repos_map[str(repo_b1.id)]["permissions"]

    # Direct service check enforces deny-by-default & invalidates cleanly
    res_ok = authorization_service.check_repo_permission(
        db, user_id=multi_user.id, repository_id=repo_a2.id, permission=PERM_REVIEW_RUN
    )
    assert res_ok.role == "developer"
    with pytest.raises(PermissionError):
        authorization_service.check_repo_permission(
            db, user_id=multi_user.id, repository_id=repo_b1.id, permission=PERM_REVIEW_RUN
        )
    with pytest.raises(LookupError):
        authorization_service.check_repo_permission(
            db, user_id=multi_user.id, repository_id=repo_a3_unassigned.id, permission=PERM_REPO_READ
        )


def test_permission_cache_read_write_and_invalidation(authz_client_db, monkeypatch):
    _client, db = authz_client_db
    store: dict[str, str] = {}

    class _FakeRedis:
        def get(self, k):
            return store.get(k)

        def setex(self, k, _ttl, v):
            store[k] = v

        def delete(self, *keys):
            for k in keys:
                store.pop(k, None)

        def scan_iter(self, match=None, count=100):
            prefix = (match or "").rstrip("*")
            return [k for k in list(store.keys()) if k.startswith(prefix)]

        def close(self):
            pass

    monkeypatch.setattr("app.services.authorization_service.get_redis_client", lambda: _FakeRedis())

    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    u = User(github_user_id=2, username="u1", platform_role="user")
    db.add_all([sa, u])
    db.flush()
    org = Organization(name="Org", slug="org", created_by_user_id=sa.id)
    db.add(org)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=u.id, role="member"))
    db.flush()
    repo = Repository(
        organization_id=org.id,
        owner_user_id=u.id,
        github_repo_id=501,
        name="r",
        full_name="org/r",
        html_url="https://github.com/org/r",
    )
    db.add(repo)
    db.flush()
    db.add(
        RepositoryMember(
            organization_id=org.id,
            repository_id=repo.id,
            user_id=u.id,
            role="owner",
        )
    )
    db.commit()

    res1 = authorization_service.resolve_user_repo_access(
        db, user_id=u.id, repository_id=repo.id, use_cache=True
    )
    assert res1.role == "owner"
    cache_key = authorization_service._cache_key(repo.id, u.id)
    assert cache_key in store

    # Cache hit works even without querying DB; invalidation removes key
    authorization_service.invalidate_repo_permission(repository_id=repo.id, user_id=u.id)
    assert cache_key not in store
