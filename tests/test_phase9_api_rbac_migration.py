from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import github as github_routes
from app.api.routes import jobs as jobs_routes
from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import (
    AuditLog,
    BackgroundJob,
    GitHubInstallation,
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    ReviewMemory,
    User,
)
from app.services.auth_service import auth_service
from app.services.authorization_service import authorization_service
from app.services.github_app_service import github_app_service
from app.services.github_service import _GITHUB_TOKEN_CTX
from app.services.review_history_service import review_history_service


@pytest.fixture
def phase9_client_db(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "GITHUB_TOKEN_ENCRYPTION_KEY", "test-encryption-secret-seed-32chars")
    monkeypatch.setattr(settings, "ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK", False)
    monkeypatch.setattr(
        jobs_routes,
        "AsyncResult",
        lambda task_id, app=None: SimpleNamespace(state="PENDING", info=None),
    )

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


def _seed_multitenant_fixture(db):
    sa = User(github_user_id=1, username="sa", platform_role="super_admin")
    # Global role intentionally set to "viewer" for sam and "developer" for dana
    # to verify org repository RBAC overrides legacy User.role completely.
    sam = User(github_user_id=10, username="sam", role="viewer", platform_role="user")
    dana = User(github_user_id=20, username="dana", role="developer", platform_role="user")
    bob = User(github_user_id=30, username="bob", role="developer", platform_role="user")
    db.add_all([sa, sam, dana, bob])
    db.flush()

    org_a = Organization(name="Org Alpha", slug="org-alpha", status="active", created_by_user_id=sa.id)
    org_b = Organization(name="Org Beta", slug="org-beta", status="active", created_by_user_id=sa.id)
    db.add_all([org_a, org_b])
    db.flush()

    db.add_all([
        OrganizationMember(organization_id=org_a.id, user_id=sam.id, role="member", status="active"),
        OrganizationMember(organization_id=org_a.id, user_id=dana.id, role="member", status="active"),
        OrganizationMember(organization_id=org_b.id, user_id=bob.id, role="member", status="active"),
    ])
    db.flush()

    inst_a = GitHubInstallation(
        organization_id=org_a.id,
        installation_id=70001,
        account_login="org-alpha-gh",
        account_type="Organization",
        status="active",
        permissions={"contents": "read", "metadata": "read", "pull_requests": "read"},
    )
    db.add(inst_a)
    db.flush()

    repo_dev = Repository(
        organization_id=org_a.id,
        owner_user_id=dana.id,
        github_installation_id=inst_a.id,
        github_repo_id=80001,
        name="dev-repo",
        full_name="org-alpha-gh/dev-repo",
        html_url="https://github.com/org-alpha-gh/dev-repo",
        status="active",
        settings={"allow_developer_pr_publish": False, "auto_review_prs": False},
    )
    repo_view = Repository(
        organization_id=org_a.id,
        owner_user_id=dana.id,
        github_installation_id=inst_a.id,
        github_repo_id=80002,
        name="view-repo",
        full_name="org-alpha-gh/view-repo",
        html_url="https://github.com/org-alpha-gh/view-repo",
        status="active",
    )
    repo_owner = Repository(
        organization_id=org_a.id,
        owner_user_id=sam.id,
        github_installation_id=inst_a.id,
        github_repo_id=80003,
        name="owner-repo",
        full_name="org-alpha-gh/owner-repo",
        html_url="https://github.com/org-alpha-gh/owner-repo",
        status="active",
    )
    repo_other = Repository(
        organization_id=org_b.id,
        owner_user_id=bob.id,
        github_repo_id=80004,
        name="secret-repo",
        full_name="org-beta-gh/secret-repo",
        html_url="https://github.com/org-beta-gh/secret-repo",
        status="active",
    )
    db.add_all([repo_dev, repo_view, repo_owner, repo_other])
    db.flush()

    db.add_all([
        RepositoryMember(organization_id=org_a.id, repository_id=repo_dev.id, user_id=dana.id, role="owner"),
        RepositoryMember(organization_id=org_a.id, repository_id=repo_dev.id, user_id=sam.id, role="developer"),
        RepositoryMember(organization_id=org_a.id, repository_id=repo_view.id, user_id=dana.id, role="owner"),
        RepositoryMember(organization_id=org_a.id, repository_id=repo_view.id, user_id=sam.id, role="viewer"),
        RepositoryMember(organization_id=org_a.id, repository_id=repo_owner.id, user_id=sam.id, role="owner"),
        RepositoryMember(organization_id=org_b.id, repository_id=repo_other.id, user_id=bob.id, role="owner"),
    ])
    db.commit()

    rev_view = review_history_service.save_review(
        db=db,
        pr_data={
            "github_repo_id": 80002,
            "pull_number": 3,
            "title": "Viewer PR",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/v",
            "head_sha": "sha_view_1",
        },
        report={"summary": "Alpha viewer review", "overall_risk": "low", "static_findings": [], "ai_findings": []},
        review_comments=[],
        repository=repo_view,
    )
    rev_other = review_history_service.save_review(
        db=db,
        pr_data={
            "github_repo_id": 80004,
            "pull_number": 9,
            "title": "Secret Beta PR",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/b",
            "head_sha": "sha_beta_1",
        },
        report={"summary": "Beta secret review", "overall_risk": "high", "static_findings": [], "ai_findings": []},
        review_comments=[],
        repository=repo_other,
    )
    db.add(
        ReviewMemory(
            repository_id=repo_owner.id,
            title="Test finding",
            description="Test description",
            category="security",
            severity="low",
            file_path="a.py",
            fingerprint="fp-owner-1",
            status="open",
        )
    )
    db.add(
        BackgroundJob(
            task_id="job-org-a-webhook",
            task_type="pull_request_review",
            user_id=dana.id,
            organization_id=org_a.id,
            repository_id=repo_view.id,
            status="SUCCESS",
            payload={"owner": "org-alpha-gh", "repo_name": "view-repo", "pull_number": 3},
        )
    )
    db.add(
        BackgroundJob(
            task_id="job-org-b-secret",
            task_type="repository_review",
            user_id=bob.id,
            organization_id=org_b.id,
            repository_id=repo_other.id,
            status="SUCCESS",
            payload={"owner": "org-beta-gh", "repo_name": "secret-repo", "branch": "main"},
        )
    )
    db.commit()

    return {
        "sam": sam,
        "dana": dana,
        "bob": bob,
        "org_a": org_a,
        "org_b": org_b,
        "inst_a": inst_a,
        "repo_dev": repo_dev,
        "repo_view": repo_view,
        "repo_owner": repo_owner,
        "repo_other": repo_other,
        "rev_view": rev_view,
        "rev_other": rev_other,
    }


def test_per_repo_roles_override_global_user_role_across_all_endpoints(phase9_client_db, monkeypatch):
    client, db = phase9_client_db
    data = _seed_multitenant_fixture(db)
    sam = data["sam"]
    org_a = data["org_a"]
    org_b = data["org_b"]
    repo_dev = data["repo_dev"]
    repo_view = data["repo_view"]
    repo_owner = data["repo_owner"]
    repo_other = data["repo_other"]
    rev_view = data["rev_view"]
    rev_other = data["rev_other"]

    sam_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(sam)}"}

    # Sam has global role='viewer', yet Developer access on repo_dev succeeds:
    assert (
        client.post(
            "/review/analyze",
            headers=sam_hdr,
            json={
                "repository_id": repo_dev.id,
                "code": "x = 1\n",
                "file_path": "app.py",
                "language": "python",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/review/multi-agent",
            headers=sam_hdr,
            json={
                "repository_id": repo_dev.id,
                "use_llm": False,
                "files": [{"file_path": "app.py", "language": "Python", "content": "x = 1\n"}],
            },
        ).status_code
        == 200
    )

    enqueued = []
    monkeypatch.setattr(
        jobs_routes.repository_review_task,
        "apply_async",
        lambda *, kwargs, task_id: enqueued.append({"kwargs": kwargs, "task_id": task_id}),
    )
    job_res = client.post(
        "/jobs/repository-review",
        headers=sam_hdr,
        json={"repository_id": repo_dev.id, "owner": "org-alpha-gh", "repo_name": "dev-repo"},
    )
    assert job_res.status_code == 202
    assert len(enqueued) == 1
    created_job = db.query(BackgroundJob).filter_by(task_id=job_res.json()["job_id"]).one()
    assert created_job.organization_id == org_a.id
    assert created_job.repository_id == repo_dev.id

    # Developer can update memory settings on repo_dev, but CANNOT clear entire repo memory (owner-only)
    assert (
        client.patch(
            f"/memory/{repo_dev.id}/settings",
            headers=sam_hdr,
            json={"memory_enabled": False},
        ).status_code
        == 200
    )
    assert client.delete(f"/memory/{repo_dev.id}", headers=sam_hdr).status_code == 403

    # Owner on repo_owner CAN clear memory
    clear_res = client.delete(f"/memory/{repo_owner.id}", headers=sam_hdr)
    assert clear_res.status_code == 200
    assert clear_res.json()["deleted_count"] == 1

    # On repo_view (where Sam is Viewer), reads work and all writes return 403
    assert client.get(f"/history/pull-requests/{repo_view.id}", headers=sam_hdr).status_code == 200
    assert client.get(f"/history/review/{rev_view['review_id']}", headers=sam_hdr).status_code == 200
    assert client.get(f"/memory/{repo_view.id}", headers=sam_hdr).status_code == 200
    assert (
        client.post(
            "/review/analyze",
            headers=sam_hdr,
            json={
                "repository_id": repo_view.id,
                "code": "x = 1\n",
                "file_path": "app.py",
                "language": "python",
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/review/multi-agent",
            headers=sam_hdr,
            json={
                "repository_id": repo_view.id,
                "use_llm": False,
                "files": [{"file_path": "app.py", "language": "Python", "content": "x = 1\n"}],
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/jobs/repository-review",
            headers=sam_hdr,
            json={"owner": "org-alpha-gh", "repo_name": "view-repo"},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/memory/{repo_view.id}/settings",
            headers=sam_hdr,
            json={"memory_enabled": False},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/intelligence/search",
            headers=sam_hdr,
            json={
                "repository_id": repo_view.id,
                "commit_sha": "c1",
                "query": "auth",
                "files": [{"file_path": "a.py", "language": "Python", "content": "def f(): pass\n"}],
            },
        ).status_code
        == 403
    )

    # Read-only intelligence search works for Viewer
    assert (
        client.post(
            "/intelligence/search",
            headers=sam_hdr,
            json={"repository_id": repo_view.id, "commit_sha": "c1", "query": "auth"},
        ).status_code
        == 200
    )

    # Cross-org isolation: Sam cannot see or access Org B resources or jobs
    assert client.get(f"/history/pull-requests/{repo_other.id}", headers=sam_hdr).status_code == 404
    assert client.get(f"/history/review/{rev_other['review_id']}", headers=sam_hdr).status_code == 404
    assert client.get(f"/memory/{repo_other.id}", headers=sam_hdr).status_code == 404
    assert client.get("/jobs/job-org-b-secret", headers=sam_hdr).status_code == 404
    assert (
        client.post(
            "/intelligence/search",
            headers=sam_hdr,
            json={"repository_name": "org-beta-gh/secret-repo", "commit_sha": "c1", "query": "secret"},
        ).status_code
        == 404
    )

    # Sam CAN view Org A webhook job on repo_view because he has job:read membership
    assert client.get("/jobs/job-org-a-webhook", headers=sam_hdr).status_code == 200
    jobs_list = client.get(f"/jobs?organization_id={org_a.id}", headers=sam_hdr)
    assert jobs_list.status_code == 200
    job_ids = {j["job_id"] for j in jobs_list.json()["items"]}
    assert "job-org-a-webhook" in job_ids
    assert "job-org-b-secret" not in job_ids

    # Dashboard & history scoped strictly to accessible org repos
    dash = client.get(f"/history/dashboard?organization_id={org_a.id}", headers=sam_hdr)
    assert dash.status_code == 200
    assert dash.json()["total_repositories"] == 3
    assert client.get(f"/history/dashboard?organization_id={org_b.id}", headers=sam_hdr).status_code == 404

    # Suspended organization blocks all reads & writes immediately
    org_a.status = "suspended"
    db.commit()
    authorization_service.invalidate_org_permissions(db, organization_id=org_a.id)
    assert client.get(f"/history/pull-requests/{repo_view.id}", headers=sam_hdr).status_code == 403
    assert client.get(f"/history/dashboard?organization_id={org_a.id}", headers=sam_hdr).status_code == 403

    # Legacy POST /history/repositories cannot hijack an org repository
    dana_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(data['dana'])}"}
    conflict = client.post(
        "/history/repositories",
        headers=dana_hdr,
        json={"owner": "org-alpha-gh", "repo_name": "dev-repo"},
    )
    assert conflict.status_code == 409


def test_github_routes_use_installation_token_and_enforce_capability_and_publish_policy(
    phase9_client_db, monkeypatch
):
    client, db = phase9_client_db
    data = _seed_multitenant_fixture(db)
    sam = data["sam"]
    dana = data["dana"]
    inst_a = data["inst_a"]
    repo_dev = data["repo_dev"]
    repo_owner = data["repo_owner"]

    # Note: Sam and Dana have NO encrypted_github_token (PAT-free OAuth onboarding)
    sam_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(sam)}"}
    dana_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(dana)}"}

    observed_tokens: list[str | None] = []

    monkeypatch.setattr(
        github_app_service,
        "_mint_installation_token_from_github",
        lambda *, github_installation_id, github_repo_id=None: (
            f"ghs_scoped_{github_repo_id}",
            3000,
        ),
    )

    monkeypatch.setattr(
        github_routes,
        "fetch_pr",
        lambda owner, repo_name, pull_number: (
            observed_tokens.append(_GITHUB_TOKEN_CTX.get())
            or {
                "github_repo_id": repo_dev.github_repo_id,
                "owner": owner,
                "repo_name": repo_name,
                "pull_number": pull_number,
                "title": "Org PR",
                "state": "open",
                "base_branch": "main",
                "head_branch": "feat/x",
                "head_sha": "1234567abcdef",
                "changed_files": [],
            }
        ),
    )
    monkeypatch.setattr(
        github_routes.analysis_service,
        "analyze_pull_request",
        lambda _pr_data: {"message": "ok", "review_comments": [], "report": {"summary": "ok", "overall_risk": "low"}},
    )

    # 1. Developer runs PR review using installation token without personal PAT
    rev_res = client.post(
        "/github/pull-request/review",
        headers=sam_hdr,
        json={"owner": "org-alpha-gh", "repo_name": "dev-repo", "pull_number": 5},
    )
    assert rev_res.status_code == 200
    assert observed_tokens == [f"ghs_scoped_{repo_dev.github_repo_id}"]

    # 2. Developer cannot publish when allow_developer_pr_publish=False
    pub_dev_denied = client.post(
        "/github/pull-request/publish-review",
        headers=sam_hdr,
        json={
            "owner": "org-alpha-gh",
            "repo_name": "dev-repo",
            "pull_number": 5,
            "event": "COMMENT",
            "body": "LGTM",
            "comments": [],
            "head_sha": "1234567abcdef",
        },
    )
    assert pub_dev_denied.status_code == 403

    # 3. Even Owner is blocked when GitHub App installation lacks pull_requests:write
    pub_cap_denied = client.post(
        "/github/pull-request/publish-review",
        headers=dana_hdr,
        json={
            "owner": "org-alpha-gh",
            "repo_name": "dev-repo",
            "pull_number": 5,
            "event": "COMMENT",
            "body": "LGTM",
            "comments": [],
            "head_sha": "1234567abcdef",
        },
    )
    assert pub_cap_denied.status_code == 403
    assert "pull_requests:write" in pub_cap_denied.json()["detail"]

    # 4. Grant pull_requests:write on installation and enable allow_developer_pr_publish
    inst_a.permissions = {"contents": "read", "metadata": "read", "pull_requests": "write"}
    repo_dev.settings = {"allow_developer_pr_publish": True, "auto_review_prs": False}
    db.commit()
    authorization_service.invalidate_repo_permission(repository_id=repo_dev.id)

    monkeypatch.setattr(
        github_routes,
        "publish_review",
        lambda **_kw: {
            "review_id": 99123,
            "review_url": "https://github.com/org-alpha-gh/dev-repo/pull/5#review-99123",
            "state": "COMMENTED",
            "submitted_at": "2026-12-20T00:00:00Z",
        },
    )

    pub_ok = client.post(
        "/github/pull-request/publish-review",
        headers=sam_hdr,
        json={
            "owner": "org-alpha-gh",
            "repo_name": "dev-repo",
            "pull_number": 5,
            "event": "COMMENT",
            "body": "LGTM",
            "comments": [],
            "head_sha": "1234567abcdef",
            "db_review_id": rev_res.json()["review_id"],
        },
    )
    assert pub_ok.status_code == 200
    assert pub_ok.json()["db_status"] == "published"
    audit = db.query(AuditLog).filter_by(action="pr.review_published", repository_id=repo_dev.id).one()
    assert audit.actor_user_id == sam.id

    # Cross-repo db_review_id mismatch is blocked
    pub_mismatch = client.post(
        "/github/pull-request/publish-review",
        headers=sam_hdr,
        json={
            "owner": "org-alpha-gh",
            "repo_name": "owner-repo",
            "pull_number": 1,
            "event": "COMMENT",
            "body": "Mismatch",
            "comments": [],
            "head_sha": "1234567abcdef",
            "db_review_id": rev_res.json()["review_id"],
        },
    )
    assert pub_mismatch.status_code == 403
    assert repo_owner.id != repo_dev.id
