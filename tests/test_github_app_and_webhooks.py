import hashlib
import hmac
import json
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import (
    BackgroundJob,
    GitHubInstallation,
    Organization,
    OrganizationMember,
    Repository,
    User,
)
from app.services import github_app_service as gh_app_mod
from app.services.auth_service import auth_service
from app.services.github_app_service import github_app_service
from app.services.github_service import _GITHUB_TOKEN_CTX, github_services
from app.services.repository_service import repository_service


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key: str):
        return self.store.get(key)

    def setex(self, key: str, _ttl: int, value: str):
        self.store[key] = value
        return True

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    def scan_iter(self, match: str = "*", count: int = 100):
        prefix = match.removesuffix("*")
        return [k for k in list(self.store.keys()) if k.startswith(prefix)]

    def delete(self, *keys: str):
        deleted = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                deleted += 1
        return deleted

    def close(self):
        return None


def _generate_rsa_keypair() -> tuple[str, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return priv_pem, pub_pem


def _sign_webhook(secret: str, payload: dict) -> tuple[bytes, str]:
    body = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return body, sig


@pytest.fixture
def gh_app_client_db(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "GITHUB_TOKEN_ENCRYPTION_KEY", "test-encryption-secret-seed-32chars")
    monkeypatch.setattr(settings, "GITHUB_APP_ID", "123456")
    monkeypatch.setattr(settings, "GITHUB_APP_SLUG", "codesentinel-test")
    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", "test-webhook-secret-xyz")
    monkeypatch.setattr(settings, "ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK", False)

    fake_redis = _FakeRedis()
    monkeypatch.setattr(gh_app_mod, "get_redis_client", lambda: fake_redis)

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
            yield client, db, fake_redis
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def _seed_orgs_and_users(db):
    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    org_admin = User(github_user_id=2, username="org_admin", platform_role="user")
    member = User(github_user_id=3, username="regular_member", platform_role="user")
    owner = User(github_user_id=4, username="repo_owner", platform_role="user")
    db.add_all([sa, org_admin, member, owner])
    db.flush()

    org_a = Organization(name="Org Alpha", slug="org-alpha", status="active", created_by_user_id=sa.id)
    org_b = Organization(name="Org Beta", slug="org-beta", status="active", created_by_user_id=sa.id)
    db.add_all([org_a, org_b])
    db.flush()

    db.add_all([
        OrganizationMember(organization_id=org_a.id, user_id=org_admin.id, role="org_admin", status="active"),
        OrganizationMember(organization_id=org_a.id, user_id=member.id, role="member", status="active"),
        OrganizationMember(organization_id=org_a.id, user_id=owner.id, role="member", status="active"),
        OrganizationMember(organization_id=org_b.id, user_id=org_admin.id, role="org_admin", status="active"),
    ])
    db.commit()
    return sa, org_admin, member, owner, org_a, org_b


def test_global_github_token_fallback_disabled_by_default(monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_TOKEN", "ghp_global_leak_token")
    monkeypatch.setattr(settings, "ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK", False)

    with pytest.raises(RuntimeError, match="GitHub authentication token is not available"):
        github_services._get_client()

    monkeypatch.setattr(settings, "ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK", True)
    client = github_services._get_client()
    assert client is not None


def test_github_app_jwt_setup_link_and_conflict(gh_app_client_db, monkeypatch):
    client, db, _ = gh_app_client_db
    sa, org_admin, member, _owner, org_a, org_b = _seed_orgs_and_users(db)

    priv_pem, pub_pem = _generate_rsa_keypair()
    monkeypatch.setattr(settings, "GITHUB_APP_PRIVATE_KEY", priv_pem)

    app_jwt = github_app_service.create_app_jwt()
    decoded = jwt.decode(app_jwt, pub_pem, algorithms=["RS256"])
    assert decoded["iss"] == "123456"
    assert decoded["exp"] > decoded["iat"]

    monkeypatch.setattr(
        github_app_service,
        "fetch_installation_metadata",
        lambda installation_id: {
            "installation_id": installation_id,
            "account_login": "org-alpha-gh",
            "account_type": "Organization",
            "status": "active",
            "permissions": {"contents": "read", "metadata": "read", "pull_requests": "read"},
        },
    )

    member_headers = {"Authorization": f"Bearer {auth_service.create_access_token(member)}"}
    res_forbidden = client.get(
        f"/api/v1/organizations/{org_a.id}/github/installations/setup-url",
        headers=member_headers,
    )
    assert res_forbidden.status_code == 403

    admin_headers = {"Authorization": f"Bearer {auth_service.create_access_token(org_admin)}"}
    res_setup = client.get(
        f"/api/v1/organizations/{org_a.id}/github/installations/setup-url",
        headers=admin_headers,
    )
    assert res_setup.status_code == 200
    setup_data = res_setup.json()
    assert "codesentinel-test" in setup_data["setup_url"]

    # Linking org_a state against org_b must return 403
    sa_headers = {"Authorization": f"Bearer {auth_service.create_access_token(sa)}"}
    res_wrong_org = client.post(
        f"/api/v1/organizations/{org_b.id}/github/installations",
        headers=sa_headers,
        json={"installation_id": 77701, "state": setup_data["state"]},
    )
    assert res_wrong_org.status_code == 403

    # Valid link to org_a
    res_link = client.post(
        f"/api/v1/organizations/{org_a.id}/github/installations",
        headers=admin_headers,
        json={"installation_id": 77701, "state": setup_data["state"]},
    )
    assert res_link.status_code == 201
    assert res_link.json()["installation_id"] == 77701
    assert res_link.json()["account_login"] == "org-alpha-gh"

    # Cross-org conflict for same installation_id
    res_conflict = client.post(
        f"/api/v1/organizations/{org_b.id}/github/installations",
        headers=sa_headers,
        json={"installation_id": 77701},
    )
    assert res_conflict.status_code == 409


def test_least_privilege_installation_token_cache_and_capability_ceiling(gh_app_client_db, monkeypatch):
    _client, db, fake_redis = gh_app_client_db
    _sa, _org_admin, _member, owner, org_a, _org_b = _seed_orgs_and_users(db)

    priv_pem, _ = _generate_rsa_keypair()
    monkeypatch.setattr(settings, "GITHUB_APP_PRIVATE_KEY", priv_pem)

    inst = GitHubInstallation(
        organization_id=org_a.id,
        installation_id=88801,
        account_login="org-alpha-gh",
        account_type="Organization",
        status="active",
        permissions={"contents": "read", "metadata": "read", "pull_requests": "read"},
    )
    db.add(inst)
    db.flush()

    repo = Repository(
        organization_id=org_a.id,
        owner_user_id=owner.id,
        github_installation_id=inst.id,
        github_repo_id=99001,
        name="service-api",
        full_name="org-alpha-gh/service-api",
        html_url="https://github.com/org-alpha-gh/service-api",
        status="active",
    )
    db.add(repo)
    db.commit()

    posted_bodies: list[dict | None] = []

    class _FakeResp:
        status_code = 201

        def raise_for_status(self):
            return None

        def json(self):
            return {"token": "ghs_least_priv_scoped", "expires_at": "2099-01-01T00:00:00Z"}

    class _FakeHttpxClient:
        def __init__(self, timeout=10.0):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, _url, headers=None, json=None):
            posted_bodies.append(json)
            return _FakeResp()

    monkeypatch.setattr(httpx, "Client", _FakeHttpxClient)

    # Capability ceiling rejects pull_requests:write when installation only has pull_requests:read
    with pytest.raises(PermissionError, match="pull_requests:write"):
        github_app_service.get_repository_installation_token(
            db,
            repository=repo,
            required_capability="pull_requests",
            required_level="write",
        )
    assert len(posted_bodies) == 0

    # contents:read succeeds, scopes to repository_ids=[99001], and caches in Redis
    tok1 = github_app_service.get_repository_installation_token(
        db,
        repository=repo,
        required_capability="contents",
        required_level="read",
    )
    tok2 = github_app_service.get_repository_installation_token(
        db,
        repository=repo,
        required_capability="contents",
        required_level="read",
    )
    assert tok1 == "ghs_least_priv_scoped"
    assert tok2 == "ghs_least_priv_scoped"
    assert len(posted_bodies) == 1
    assert posted_bodies[0] == {"repository_ids": [99001]}
    assert "codesentinel:gh_app_tok:88801:99001" in fake_redis.store


def test_connect_repo_uses_installation_token_without_user_pat(gh_app_client_db, monkeypatch):
    _client, db, _ = gh_app_client_db
    sa, _org_admin, _member, owner, org_a, _org_b = _seed_orgs_and_users(db)

    inst = GitHubInstallation(
        organization_id=org_a.id,
        installation_id=88802,
        account_login="org-alpha-gh",
        account_type="Organization",
        status="active",
        permissions={"contents": "read", "metadata": "read"},
    )
    db.add(inst)
    db.commit()

    observed_tokens: list[str | None] = []
    monkeypatch.setattr(
        github_app_service,
        "get_installation_access_token",
        lambda *_args, **_kwargs: "ghs_install_connect_tok",
    )

    def _fake_get_repo_detail(owner_arg: str, repo_arg: str):
        observed_tokens.append(_GITHUB_TOKEN_CTX.get())
        return {
            "github_repo_id": 55501,
            "name": repo_arg,
            "full_name": f"{owner_arg}/{repo_arg}",
            "url": f"https://github.com/{owner_arg}/{repo_arg}",
            "description": "Connected via GitHub App",
            "default_branch": "main",
            "private": True,
        }

    monkeypatch.setattr(github_services, "get_repo_detail", _fake_get_repo_detail)

    repo, _org = repository_service.connect_repository_to_organization(
        db,
        org_id=org_a.id,
        owner="org-alpha-gh",
        repo_name="app-repo",
        actor_user=sa,
        initial_owner_user_id=owner.id,
        github_installation_id=inst.id,
    )
    assert observed_tokens == ["ghs_install_connect_tok"]
    assert repo.github_installation_id == inst.id
    assert repo.owner_user_id == owner.id


def test_webhook_signature_replay_lifecycle_and_pr_autotrigger(gh_app_client_db, monkeypatch):
    client, db, fake_redis = gh_app_client_db
    _sa, _org_admin, _member, owner, org_a, _org_b = _seed_orgs_and_users(db)

    inst = GitHubInstallation(
        organization_id=org_a.id,
        installation_id=90001,
        account_login="org-alpha-gh",
        account_type="Organization",
        status="active",
        permissions={"contents": "read", "pull_requests": "write"},
    )
    db.add(inst)
    db.flush()

    repo = Repository(
        organization_id=org_a.id,
        owner_user_id=owner.id,
        github_installation_id=inst.id,
        github_repo_id=44401,
        name="core-backend",
        full_name="org-alpha-gh/core-backend",
        html_url="https://github.com/org-alpha-gh/core-backend",
        status="active",
        settings={"auto_review_prs": True},
    )
    repo_removed = Repository(
        organization_id=org_a.id,
        owner_user_id=owner.id,
        github_installation_id=inst.id,
        github_repo_id=44402,
        name="legacy-service",
        full_name="org-alpha-gh/legacy-service",
        html_url="https://github.com/org-alpha-gh/legacy-service",
        status="active",
    )
    db.add_all([repo, repo_removed])
    db.commit()

    fake_redis.store["codesentinel:gh_app_tok:90001:44401"] = "cached-tok"

    # 1. Invalid signature -> 401
    bad_body = json.dumps({"action": "opened"}).encode("utf-8")
    res_bad = client.post(
        "/api/v1/webhooks/github",
        content=bad_body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-bad",
            "X-Hub-Signature-256": "sha256=deadbeef",
        },
    )
    assert res_bad.status_code == 401

    # 2. pull_request opened -> enqueues deduplicated task
    enqueued: list[dict] = []
    import app.tasks.review_tasks as review_tasks_mod

    monkeypatch.setattr(
        review_tasks_mod,
        "pull_request_review_task",
        SimpleNamespace(
            apply_async=lambda kwargs=None, task_id=None: enqueued.append(
                {"kwargs": kwargs, "task_id": task_id}
            )
        ),
    )

    pr_payload = {
        "action": "opened",
        "number": 12,
        "repository": {"id": 44401},
        "pull_request": {"number": 12},
    }
    pr_body, pr_sig = _sign_webhook("test-webhook-secret-xyz", pr_payload)
    res_pr = client.post(
        "/api/v1/webhooks/github",
        content=pr_body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-pr-1",
            "X-Hub-Signature-256": pr_sig,
        },
    )
    assert res_pr.status_code == 200
    assert res_pr.json()["status"] == "processed"
    assert res_pr.json()["details"]["handled"] is True
    assert len(enqueued) == 1
    assert enqueued[0]["kwargs"]["pull_number"] == 12
    assert db.query(BackgroundJob).count() == 1

    # 3. Replay delivery ID -> ignored
    res_replay = client.post(
        "/api/v1/webhooks/github",
        content=pr_body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "deliv-pr-1",
            "X-Hub-Signature-256": pr_sig,
        },
    )
    assert res_replay.status_code == 200
    assert res_replay.json()["status"] == "duplicate_ignored"
    assert len(enqueued) == 1

    # 4. repository renamed -> updates full_name
    rename_payload = {
        "action": "renamed",
        "repository": {
            "id": 44401,
            "name": "core-api",
            "full_name": "org-alpha-gh/core-api",
            "html_url": "https://github.com/org-alpha-gh/core-api",
        },
    }
    rename_body, rename_sig = _sign_webhook("test-webhook-secret-xyz", rename_payload)
    res_rename = client.post(
        "/api/v1/webhooks/github",
        content=rename_body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "repository",
            "X-GitHub-Delivery": "deliv-rename-1",
            "X-Hub-Signature-256": rename_sig,
        },
    )
    assert res_rename.status_code == 200
    db.refresh(repo)
    assert repo.full_name == "org-alpha-gh/core-api"

    # 5. installation_repositories removed -> disconnects repo_removed
    removed_payload = {
        "action": "removed",
        "installation": {"id": 90001},
        "repositories_removed": [{"id": 44402}],
    }
    removed_body, removed_sig = _sign_webhook("test-webhook-secret-xyz", removed_payload)
    res_removed = client.post(
        "/api/v1/webhooks/github",
        content=removed_body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "installation_repositories",
            "X-GitHub-Delivery": "deliv-removed-1",
            "X-Hub-Signature-256": removed_sig,
        },
    )
    assert res_removed.status_code == 200
    db.refresh(repo_removed)
    assert repo_removed.status == "disconnected"

    # 6. installation suspend -> suspends installation & invalidates cached tokens
    suspend_payload = {"action": "suspend", "installation": {"id": 90001}}
    suspend_body, suspend_sig = _sign_webhook("test-webhook-secret-xyz", suspend_payload)
    res_suspend = client.post(
        "/api/v1/webhooks/github",
        content=suspend_body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "installation",
            "X-GitHub-Delivery": "deliv-suspend-1",
            "X-Hub-Signature-256": suspend_sig,
        },
    )
    assert res_suspend.status_code == 200
    db.refresh(inst)
    assert inst.status == "suspended"
    assert "codesentinel:gh_app_tok:90001:44401" not in fake_redis.store

    # 7. repository transferred to external owner -> disconnects
    transfer_payload = {
        "action": "transferred",
        "repository": {
            "id": 44401,
            "name": "core-api",
            "full_name": "other-org/core-api",
            "html_url": "https://github.com/other-org/core-api",
            "owner": {"login": "other-org"},
        },
    }
    transfer_body, transfer_sig = _sign_webhook("test-webhook-secret-xyz", transfer_payload)
    res_transfer = client.post(
        "/api/v1/webhooks/github",
        content=transfer_body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "repository",
            "X-GitHub-Delivery": "deliv-transfer-1",
            "X-Hub-Signature-256": transfer_sig,
        },
    )
    assert res_transfer.status_code == 200
    db.refresh(repo)
    assert repo.status == "disconnected"
