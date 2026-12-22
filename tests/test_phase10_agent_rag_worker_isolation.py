from types import SimpleNamespace

import pytest
from celery.exceptions import Retry
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents.nodes.coordinator import coordinator_prepare_node
from app.config import settings
from app.database.base import Base
from app.models import (
    BackgroundJob,
    Finding,
    GitHubInstallation,
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    Review,
    TestExecution,
    User,
)
from app.services import embedding_service as emb_module
from app.services import rag_service as rag_module
from app.services.agent_tool_service import (
    GetPreviousReviewFindingsInput,
    RepositoryToolToolkit,
)
from app.services.embedding_service import EmbeddingService
from app.services.github_app_service import github_app_service
from app.services.github_service import _GITHUB_TOKEN_CTX, github_services
from app.services.job_service import job_service
from app.services.rag_service import PostgresVectorStore, RAGService
from app.services.repository_context_service import RepositoryContextService
from app.services.review_history_service import review_history_service
from app.tasks import review_tasks, test_tasks
from app.tasks.review_tasks import pull_request_review_task, repository_review_task
from app.tasks.test_tasks import run_sandbox_tests_task


@pytest.fixture
def phase10_db(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK", False)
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
    monkeypatch.setattr(review_tasks, "SessionLocal", session_local)
    monkeypatch.setattr(test_tasks, "SessionLocal", session_local)
    monkeypatch.setattr(repository_review_task, "update_state", lambda **_kw: None)
    monkeypatch.setattr(pull_request_review_task, "update_state", lambda **_kw: None)
    monkeypatch.setattr(run_sandbox_tests_task, "update_state", lambda **_kw: None)

    db = session_local()
    try:
        sa = User(github_user_id=1, username="sa", platform_role="super_admin")
        owner_a = User(github_user_id=10, username="owner_a", platform_role="user")
        dev_a = User(github_user_id=20, username="dev_a", role="viewer", platform_role="user")
        viewer_a = User(github_user_id=30, username="viewer_a", role="developer", platform_role="user")
        owner_b = User(github_user_id=40, username="owner_b", platform_role="user")
        db.add_all([sa, owner_a, dev_a, viewer_a, owner_b])
        db.flush()

        org_a = Organization(name="Org Alpha", slug="org-alpha", status="active", created_by_user_id=sa.id)
        org_b = Organization(name="Org Beta", slug="org-beta", status="active", created_by_user_id=sa.id)
        db.add_all([org_a, org_b])
        db.flush()

        db.add_all([
            OrganizationMember(organization_id=org_a.id, user_id=owner_a.id, role="member", status="active"),
            OrganizationMember(organization_id=org_a.id, user_id=dev_a.id, role="member", status="active"),
            OrganizationMember(organization_id=org_a.id, user_id=viewer_a.id, role="member", status="active"),
            OrganizationMember(organization_id=org_b.id, user_id=owner_b.id, role="member", status="active"),
        ])
        db.flush()

        inst_a = GitHubInstallation(
            organization_id=org_a.id,
            installation_id=61001,
            account_login="shared",
            account_type="Organization",
            status="active",
            permissions={"contents": "read", "metadata": "read", "pull_requests": "read"},
        )
        inst_b = GitHubInstallation(
            organization_id=org_b.id,
            installation_id=62001,
            account_login="shared",
            account_type="Organization",
            status="active",
            permissions={"contents": "read", "metadata": "read", "pull_requests": "read"},
        )
        db.add_all([inst_a, inst_b])
        db.flush()

        repo_a = Repository(
            organization_id=org_a.id,
            owner_user_id=owner_a.id,
            github_installation_id=inst_a.id,
            github_repo_id=71001,
            name="core",
            full_name="shared/core",
            html_url="https://github.com/shared/core",
            status="active",
        )
        repo_b = Repository(
            organization_id=org_b.id,
            owner_user_id=owner_b.id,
            github_installation_id=inst_b.id,
            github_repo_id=72001,
            name="core",
            full_name="shared/core",
            html_url="https://github.com/shared/core",
            status="active",
        )
        db.add_all([repo_a, repo_b])
        db.flush()

        db.add_all([
            RepositoryMember(organization_id=org_a.id, repository_id=repo_a.id, user_id=owner_a.id, role="owner"),
            RepositoryMember(organization_id=org_a.id, repository_id=repo_a.id, user_id=dev_a.id, role="developer"),
            RepositoryMember(organization_id=org_a.id, repository_id=repo_a.id, user_id=viewer_a.id, role="viewer"),
            RepositoryMember(organization_id=org_b.id, repository_id=repo_b.id, user_id=owner_b.id, role="owner"),
        ])
        db.commit()

        yield {
            "session_local": session_local,
            "db": db,
            "owner_a": owner_a,
            "dev_a": dev_a,
            "viewer_a": viewer_a,
            "owner_b": owner_b,
            "org_a": org_a,
            "org_b": org_b,
            "inst_a": inst_a,
            "repo_a": repo_a,
            "repo_b": repo_b,
        }
    finally:
        db.close()
        Base.metadata.drop_all(engine)


def test_worker_uses_installation_token_and_blocks_permission_revocation(phase10_db, monkeypatch):
    db = phase10_db["db"]
    session_local = phase10_db["session_local"]
    dev_a = phase10_db["dev_a"]
    viewer_a = phase10_db["viewer_a"]
    org_a = phase10_db["org_a"]
    inst_a = phase10_db["inst_a"]
    repo_a = phase10_db["repo_a"]

    monkeypatch.setattr(
        github_app_service,
        "_mint_installation_token_from_github",
        lambda *, github_installation_id, github_repo_id=None: (
            f"ghs_worker_{github_installation_id}_{github_repo_id}",
            3000,
        ),
    )

    observed_tokens: list[str | None] = []
    monkeypatch.setattr(
        github_services,
        "get_repo",
        lambda _o, _r: observed_tokens.append(_GITHUB_TOKEN_CTX.get()) or SimpleNamespace(private=True),
    )
    monkeypatch.setattr(
        github_services,
        "get_branch",
        lambda _repo, _branch: SimpleNamespace(commit=SimpleNamespace(sha="sha-worker-1")),
    )
    monkeypatch.setattr(
        github_services,
        "get_source_file",
        lambda _o, _r, _b: [{"file_path": "app.py", "language": "Python", "content": "x = 1\n"}],
    )
    monkeypatch.setattr(
        review_tasks,
        "run_review_workflow",
        lambda initial_state, on_progress=None, run_config=None: {
            "report": {
                "summary": "Worker clean",
                "overall_risk": "low",
                "static_findings": [],
                "ai_findings": [],
            }
        },
    )

    # 1. Authorized Org Developer runs task using GitHub App installation token without user PAT
    t1 = "worker-ok-1"
    job_service.create_job(
        db,
        task_id=t1,
        task_type="repository_review",
        user_id=dev_a.id,
        organization_id=org_a.id,
        repository_id=repo_a.id,
        payload={"owner": "shared", "repo_name": "core", "branch": "main"},
    )
    res1 = repository_review_task.apply(
        kwargs={
            "owner": "shared",
            "repo_name": "core",
            "branch": "main",
            "user_id": dev_a.id,
            "organization_id": org_a.id,
            "repository_id": repo_a.id,
        },
        task_id=t1,
    ).get()
    assert res1["status"] == "completed"
    assert res1["repository_id"] == repo_a.id
    assert observed_tokens == [f"ghs_worker_{inst_a.installation_id}_{repo_a.github_repo_id}"]

    # 2. Viewer (even with global User.role='developer') fails immediately WITHOUT retry
    t2 = "worker-viewer-denied"
    job_service.create_job(
        db,
        task_id=t2,
        task_type="repository_review",
        user_id=viewer_a.id,
        organization_id=org_a.id,
        repository_id=repo_a.id,
        payload={"owner": "shared", "repo_name": "core", "branch": "main"},
    )
    monkeypatch.setattr(
        repository_review_task,
        "retry",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("Must not retry PermissionError")),
    )
    with pytest.raises(PermissionError):
        repository_review_task.apply(
            kwargs={
                "owner": "shared",
                "repo_name": "core",
                "branch": "main",
                "user_id": viewer_a.id,
                "organization_id": org_a.id,
                "repository_id": repo_a.id,
            },
            task_id=t2,
            throw=True,
        )
    assert db.query(BackgroundJob).filter_by(task_id=t2).one().status == "FAILURE"

    # 3. Mid-execution developer removal aborts BEFORE persisting Review
    t3 = "worker-midrun-revoked"
    job_service.create_job(
        db,
        task_id=t3,
        task_type="repository_review",
        user_id=dev_a.id,
        organization_id=org_a.id,
        repository_id=repo_a.id,
        payload={"owner": "shared", "repo_name": "core", "branch": "feat"},
    )
    before_reviews = db.query(Review).filter_by(repository_id=repo_a.id).count()

    def _revoke_mid_run(initial_state, on_progress=None, run_config=None):
        with session_local() as s2:
            m = s2.query(RepositoryMember).filter_by(repository_id=repo_a.id, user_id=dev_a.id).one()
            s2.delete(m)
            s2.commit()
        return {"report": {"summary": "Should not save", "overall_risk": "low", "static_findings": [], "ai_findings": []}}

    monkeypatch.setattr(review_tasks, "run_review_workflow", _revoke_mid_run)
    with pytest.raises(LookupError):
        repository_review_task.apply(
            kwargs={
                "owner": "shared",
                "repo_name": "core",
                "branch": "feat",
                "user_id": dev_a.id,
                "organization_id": org_a.id,
                "repository_id": repo_a.id,
            },
            task_id=t3,
            throw=True,
        )
    assert db.query(Review).filter_by(repository_id=repo_a.id).count() == before_reviews
    assert db.query(BackgroundJob).filter_by(task_id=t3).one().status == "FAILURE"

    # 4. Revoked / suspended GitHub installation blocks pull_request_review_task cleanly
    inst_a.status = "suspended"
    db.commit()
    t4 = "worker-inst-suspended"
    job_service.create_job(
        db,
        task_id=t4,
        task_type="pull_request_review",
        user_id=phase10_db["owner_a"].id,
        organization_id=org_a.id,
        repository_id=repo_a.id,
        payload={"owner": "shared", "repo_name": "core", "pull_number": 4},
    )
    with pytest.raises(PermissionError, match="suspended"):
        pull_request_review_task.apply(
            kwargs={
                "owner": "shared",
                "repo_name": "core",
                "pull_number": 4,
                "user_id": phase10_db["owner_a"].id,
                "organization_id": org_a.id,
                "repository_id": repo_a.id,
            },
            task_id=t4,
            throw=True,
        )
    assert db.query(BackgroundJob).filter_by(task_id=t4).one().status == "FAILURE"
    assert not isinstance(Retry(), PermissionError)


def test_sandbox_task_and_cross_tenant_rag_and_agent_tools_isolation(phase10_db, monkeypatch):
    db = phase10_db["db"]
    owner_a = phase10_db["owner_a"]
    dev_a = phase10_db["dev_a"]
    viewer_a = phase10_db["viewer_a"]
    owner_b = phase10_db["owner_b"]
    org_a = phase10_db["org_a"]
    org_b = phase10_db["org_b"]
    repo_a = phase10_db["repo_a"]
    repo_b = phase10_db["repo_b"]

    # 1. Seed reviews & findings for repo_a and repo_b (same full_name='shared/core')
    saved_a = review_history_service.save_repository_review(
        db=db,
        repository=repo_a,
        branch="main",
        commit_sha="sha-a",
        report={
            "summary": "Alpha",
            "overall_risk": "high",
            "static_findings": [],
            "ai_findings": [
                {
                    "category": "security",
                    "severity": "high",
                    "title": "Alpha Secret Finding",
                    "description": "Alpha issue",
                    "file_path": "auth.py",
                    "line": 1,
                }
            ],
        },
    )
    review_history_service.save_repository_review(
        db=db,
        repository=repo_b,
        branch="main",
        commit_sha="sha-b",
        report={
            "summary": "Beta",
            "overall_risk": "critical",
            "static_findings": [],
            "ai_findings": [
                {
                    "category": "security",
                    "severity": "critical",
                    "title": "Beta Confidential Finding",
                    "description": "Beta issue",
                    "file_path": "auth.py",
                    "line": 2,
                }
            ],
        },
    )

    # 2. run_sandbox_tests_task authorizes multi-tenant developer & rejects viewer/other-org BEFORE docker run
    docker_runs = {"count": 0}

    class _FakeRunner:
        def run_tests(self, files, generated_tests):
            docker_runs["count"] += 1
            return {"status": "passed", "duration_seconds": 0.1}

    monkeypatch.setattr(test_tasks, "PythonDockerTestRunner", _FakeRunner)

    with pytest.raises(PermissionError):
        run_sandbox_tests_task.apply(
            kwargs={
                "files": [],
                "generated_tests": [],
                "review_id": saved_a["review_id"],
                "user_id": viewer_a.id,
            },
            task_id="test-task-viewer-denied",
            throw=True,
        )
    assert docker_runs["count"] == 0

    with pytest.raises(LookupError):
        run_sandbox_tests_task.apply(
            kwargs={
                "files": [],
                "generated_tests": [],
                "review_id": saved_a["review_id"],
                "user_id": owner_b.id,
            },
            task_id="test-task-cross-org-denied",
            throw=True,
        )
    assert docker_runs["count"] == 0

    ok_res = run_sandbox_tests_task.apply(
        kwargs={
            "files": [],
            "generated_tests": [],
            "review_id": saved_a["review_id"],
            "user_id": dev_a.id,
        },
        task_id="test-task-dev-ok",
    ).get()
    assert ok_res["status"] == "passed"
    assert docker_runs["count"] == 1
    assert db.query(TestExecution).filter_by(review_id=saved_a["review_id"]).count() == 1

    # 3. Cross-tenant RAG isolation with identical repository_name='shared/core' and commit_sha
    emb = EmbeddingService()
    monkeypatch.setattr(emb, "resolve_provider_and_model", lambda: ("local", "local-hash-128"))
    monkeypatch.setattr(emb_module, "embedding_service", emb)
    monkeypatch.setattr(rag_module, "embedding_service", emb)

    rag = RAGService(store=PostgresVectorStore())
    rag.index_files(
        repository_name="shared/core",
        branch="main",
        commit_sha="sha-shared",
        files=[{"file_path": "alpha_only.py", "language": "Python", "content": "def alpha_secret():\n    return 'a'\n"}],
        organization_id=org_a.id,
        repository_id=repo_a.id,
        db=db,
    )
    rag.index_files(
        repository_name="shared/core",
        branch="main",
        commit_sha="sha-shared",
        files=[{"file_path": "beta_only.py", "language": "Python", "content": "def beta_secret():\n    return 'b'\n"}],
        organization_id=org_b.id,
        repository_id=repo_b.id,
        db=db,
    )

    hits_a = rag.search(
        repository_name="shared/core",
        commit_sha="sha-shared",
        query="secret",
        db=db,
        organization_id=org_a.id,
        repository_id=repo_a.id,
    )
    assert [h.file_path for h in hits_a] == ["alpha_only.py"]

    with pytest.raises(PermissionError, match="mismatch"):
        rag.search(
            repository_name="shared/core",
            commit_sha="sha-shared",
            query="secret",
            db=db,
            organization_id=org_b.id,
            repository_id=repo_a.id,
        )

    # 4. RepositoryToolToolkit isolates historical findings across orgs/repos even with identical full_name
    ctx = RepositoryContextService().build_context_from_files(
        repository="shared/core",
        branch="main",
        commit_sha="sha-shared",
        files=[{"file_path": "alpha_only.py", "language": "Python", "content": "def alpha_secret():\n    return 'a'\n"}],
    )
    toolkit = RepositoryToolToolkit(
        ctx=ctx,
        files=[],
        db=db,
        rag=rag,
        organization_id=org_a.id,
        repository_id=repo_a.id,
        user_id=owner_a.id,
    )
    prev_findings = toolkit._get_previous_review_findings(GetPreviousReviewFindingsInput(limit=10))
    titles = [item["title"] for item in prev_findings]
    assert "Alpha Secret Finding" in titles
    assert "Beta Confidential Finding" not in titles
    assert db.query(Finding).count() == 2

    # 5. Coordinator rejects mismatched organization_id when loading review memory
    out_state = coordinator_prepare_node(
        {
            "files": [{"file_path": "alpha_only.py", "language": "Python", "content": "def alpha_secret():\n    return 'a'\n"}],
            "repository": "shared/core",
            "branch": "main",
            "commit_sha": "sha-shared",
            "organization_id": org_b.id,
            "repository_id": repo_a.id,
            "use_llm": False,
        },
        config={"configurable": {"db": db}},
    )
    assert out_state.get("memory_summary") == {}
    assert out_state.get("retrieved_chunks") == []
