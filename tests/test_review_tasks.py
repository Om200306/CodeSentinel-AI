from types import SimpleNamespace

import pytest
from celery.exceptions import Retry
from github.GithubException import GithubException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.celery_app import celery_app
from app.database.base import Base
from app.models import (
    BackgroundJob,
    Finding,
    PullRequest,
    Repository,
    Review,
    TestExecution,
    User,
)
from app.services.github_service import github_services
from app.services.job_service import job_service
from app.tasks import review_tasks, test_tasks
from app.tasks.review_tasks import pull_request_review_task, repository_review_task
from app.tasks.test_tasks import run_sandbox_tests_task


@pytest.fixture
def db_setup(monkeypatch):
    engine = create_engine("sqlite:///:memory:")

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

    prev_broker = celery_app.conf.get("broker_url")
    prev_backend = celery_app.conf.get("result_backend")
    prev_cached_backend = celery_app.__dict__.pop("backend", None)
    celery_app.conf.update(broker_url="memory://", result_backend="cache+memory://")

    db = session_local()
    try:
        user = User(github_user_id=101, username="octocat")
        db.add(user)
        db.commit()
        db.refresh(user)
        yield session_local, user
    finally:
        db.close()
        celery_app.conf.update(broker_url=prev_broker, result_backend=prev_backend)
        celery_app.__dict__.pop("backend", None)
        if prev_cached_backend is not None:
            celery_app.__dict__["backend"] = prev_cached_backend
        Base.metadata.drop_all(engine)


def test_tasks_registered_in_celery():
    assert "codesentinel.tasks.repository_review" in celery_app.tasks
    assert "codesentinel.tasks.pull_request_review" in celery_app.tasks
    assert "codesentinel.tasks.run_sandbox_tests" in celery_app.tasks


def test_repository_review_task_runs_and_persists_progress_and_review(db_setup, monkeypatch):
    session_local, user = db_setup
    task_id = "repo-task-1"
    stages_seen: list[str] = []

    with session_local() as db:
        job_service.create_job(
            db,
            task_id=task_id,
            task_type="repository_review",
            user_id=user.id,
            payload={"owner": "octocat", "repo_name": "demo", "branch": "main"},
        )

    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9001,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )
    monkeypatch.setattr(github_services, "get_repo", lambda owner, repo_name: SimpleNamespace())
    monkeypatch.setattr(
        github_services,
        "get_branch",
        lambda repo, branch: SimpleNamespace(commit=SimpleNamespace(sha="deadbeef1234")),
    )
    monkeypatch.setattr(
        github_services,
        "get_source_file",
        lambda owner, repo_name, branch: [
            {"file_path": "app.py", "language": "Python", "content": "x = 1\n"}
        ],
    )

    def _fake_workflow(initial_state, compiled_graph=None, on_progress=None):
        for st in (
            "Running static analysis",
            "Running security analysis",
            "Running AI review",
            "Generating tests",
            "Executing Docker tests",
            "Generating final report",
        ):
            stages_seen.append(st)
            if on_progress:
                on_progress(st)
        return {
            "report": {
                "summary": "Repo review complete",
                "overall_risk": "low",
                "static_findings": [
                    {
                        "tool": "ruff",
                        "rule_id": "F841",
                        "severity": "LOW",
                        "message": "Unused variable",
                        "file_path": "app.py",
                        "line": 1,
                        "category": "code_quality",
                    }
                ],
                "ai_findings": [],
                "test_execution_results": {"status": "passed", "duration_seconds": 0.3},
            }
        }

    monkeypatch.setattr(review_tasks, "run_review_workflow", _fake_workflow)
    monkeypatch.setattr(repository_review_task, "update_state", lambda **kwargs: None)

    result = repository_review_task.apply(
        kwargs={
            "owner": "octocat",
            "repo_name": "demo",
            "branch": "main",
            "user_id": user.id,
        },
        task_id=task_id,
    ).get()

    assert result["status"] == "completed"
    assert result["commit_sha"] == "deadbeef1234"
    assert "Running AI review" in stages_seen

    with session_local() as db:
        job = db.query(BackgroundJob).filter_by(task_id=task_id).one()
        assert job.status == "SUCCESS"
        assert job.progress == 100
        assert job.review_id == result["review_id"]

        review = db.get(Review, result["review_id"])
        assert review is not None
        assert review.review_type == "repository"
        assert review.branch == "main"
        assert db.query(Finding).filter_by(review_id=review.id).count() == 1
        assert db.query(TestExecution).filter_by(review_id=review.id).count() == 1


def test_pull_request_review_task_persists_without_auto_publishing(db_setup, monkeypatch):
    session_local, user = db_setup
    task_id = "pr-task-1"

    with session_local() as db:
        job_service.create_job(
            db,
            task_id=task_id,
            task_type="pull_request_review",
            user_id=user.id,
            payload={"owner": "octocat", "repo_name": "demo", "pull_number": 7},
        )

    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9001,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )
    monkeypatch.setattr(
        review_tasks,
        "fetch_pull_request",
        lambda owner, repo_name, pull_number: {
            "github_repo_id": 9001,
            "owner": owner,
            "repo_name": repo_name,
            "pull_number": pull_number,
            "title": "Fix bug",
            "state": "open",
            "base_branch": "main",
            "head_branch": "fix/bug",
            "base_sha": "0000",
            "head_sha": "1111abcd",
            "html_url": f"https://github.com/{owner}/{repo_name}/pull/{pull_number}",
            "changed_files": [],
        },
    )
    monkeypatch.setattr(
        review_tasks.analysis_service,
        "analyze_pull_request",
        lambda pr_data, on_progress=None: (
            on_progress("Running AI review") if on_progress else None,
            {
                "message": "PR analysis completed.",
                "review_comments": [
                    {
                        "file_path": "a.py",
                        "line": 2,
                        "severity": "medium",
                        "body": "Check edge case",
                    }
                ],
                "report": {
                    "summary": "1 AI finding",
                    "overall_risk": "medium",
                    "static_findings": [],
                    "ai_findings": [
                        {
                            "category": "bug",
                            "severity": "medium",
                            "confidence": 0.85,
                            "title": "Edge case",
                            "description": "Empty list unhandled.",
                            "file_path": "a.py",
                            "line": 2,
                            "recommendation": "Check len(items).",
                        }
                    ],
                },
            },
        )[1],
    )
    monkeypatch.setattr(pull_request_review_task, "update_state", lambda **kwargs: None)

    result = pull_request_review_task.apply(
        kwargs={
            "owner": "octocat",
            "repo_name": "demo",
            "pull_number": 7,
            "user_id": user.id,
        },
        task_id=task_id,
    ).get()

    assert result["status"] == "completed"
    assert result["head_sha"] == "1111abcd"

    with session_local() as db:
        review = db.get(Review, result["review_id"])
        assert review is not None
        assert review.status == "completed"
        assert review.github_review_id is None
        assert db.query(PullRequest).count() == 1
        assert db.query(BackgroundJob).filter_by(task_id=task_id).one().status == "SUCCESS"


def test_pull_request_task_retries_recoverable_and_fails_non_recoverable(db_setup, monkeypatch):
    session_local, user = db_setup

    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9001,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )

    # 1. Recoverable GitHub 503 error triggers retry and sets RETRY status.
    retry_task_id = "pr-retry-task"
    with session_local() as db:
        job_service.create_job(
            db,
            task_id=retry_task_id,
            task_type="pull_request_review",
            user_id=user.id,
            payload={"owner": "octocat", "repo_name": "demo", "pull_number": 9},
        )

    def _raise_503(**_kwargs):
        exc = GithubException(status=503, data={"message": "Service Unavailable"}, headers={})
        raise RuntimeError("GitHub API error") from exc

    monkeypatch.setattr(review_tasks, "fetch_pull_request", _raise_503)
    monkeypatch.setattr(pull_request_review_task, "update_state", lambda **kwargs: None)

    def _raise_retry(exc=None, countdown=None):
        raise Retry(exc=exc, when=countdown)

    monkeypatch.setattr(pull_request_review_task, "retry", _raise_retry)

    with pytest.raises(Retry):
        pull_request_review_task.apply(
            kwargs={
                "owner": "octocat",
                "repo_name": "demo",
                "pull_number": 9,
                "user_id": user.id,
            },
            task_id=retry_task_id,
            throw=True,
        )

    with session_local() as db:
        job = db.query(BackgroundJob).filter_by(task_id=retry_task_id).one()
        assert job.status == "RETRY"
        assert "GitHub API error" in (job.error_message or "")

    # 2. Non-recoverable 404 error fails immediately without retry.
    fail_task_id = "pr-fail-task"
    with session_local() as db:
        job_service.create_job(
            db,
            task_id=fail_task_id,
            task_type="pull_request_review",
            user_id=user.id,
            payload={"owner": "octocat", "repo_name": "demo", "pull_number": 999},
        )

    def _raise_404(**_kwargs):
        exc = GithubException(status=404, data={"message": "Not Found"}, headers={})
        raise RuntimeError("GitHub API error: Not Found") from exc

    monkeypatch.setattr(review_tasks, "fetch_pull_request", _raise_404)

    with pytest.raises(RuntimeError, match="Not Found"):
        pull_request_review_task.apply(
            kwargs={
                "owner": "octocat",
                "repo_name": "demo",
                "pull_number": 999,
                "user_id": user.id,
            },
            task_id=fail_task_id,
        ).get()

    with session_local() as db:
        job = db.query(BackgroundJob).filter_by(task_id=fail_task_id).one()
        assert job.status == "FAILURE"
        assert job.completed_at is not None


def test_run_sandbox_tests_task_persists_test_execution(db_setup, monkeypatch):
    session_local, user = db_setup

    with session_local() as db:
        repo = Repository(
            user_id=user.id,
            github_repo_id=9001,
            name="demo",
            full_name="octocat/demo",
            html_url="https://github.com/octocat/demo",
        )
        db.add(repo)
        db.flush()
        review = Review(
            repository_id=repo.id,
            review_type="repository",
            branch="main",
            head_sha="abc123",
            status="completed",
            overall_risk="low",
            report={},
        )
        db.add(review)
        db.commit()
        review_id = review.id

    class FakeRunner:
        def run_tests(self, files, generated_tests):
            return {
                "status": "passed",
                "exit_code": 0,
                "duration_seconds": 0.55,
                "total_generated_tests": len(generated_tests),
            }

    monkeypatch.setattr(test_tasks, "PythonDockerTestRunner", FakeRunner)

    result = run_sandbox_tests_task.apply(
        kwargs={
            "files": [{"file_path": "a.py", "language": "Python", "content": "x = 1"}],
            "generated_tests": [
                {"file_path": "a.py", "framework": "pytest", "test_code": "def test_x(): pass"}
            ],
            "review_id": review_id,
        },
        task_id="sandbox-task-1",
    ).get()

    assert result["status"] == "passed"
    with session_local() as db:
        row = db.query(TestExecution).filter_by(review_id=review_id).one()
        assert row.status == "passed"
        assert row.duration_seconds == 0.55


def test_repository_review_task_does_not_mark_incomplete_ai_review_as_successful(
    db_setup,
    monkeypatch,
):
    session_local, user = db_setup
    task_id = "repo-partial-task-1"

    with session_local() as db:
        job_service.create_job(
            db,
            task_id=task_id,
            task_type="repository_review",
            user_id=user.id,
            payload={"owner": "octocat", "repo_name": "demo", "branch": "main"},
        )

    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9001,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )
    monkeypatch.setattr(github_services, "get_repo", lambda owner, repo_name: SimpleNamespace())
    monkeypatch.setattr(
        github_services,
        "get_branch",
        lambda repo, branch: SimpleNamespace(commit=SimpleNamespace(sha="deadbeef9999")),
    )
    monkeypatch.setattr(
        github_services,
        "get_source_file",
        lambda owner, repo_name, branch: [
            {"file_path": "app.py", "language": "Python", "content": "x = 1\n"}
        ],
    )

    monkeypatch.setattr(
        review_tasks,
        "run_review_workflow",
        lambda initial_state, compiled_graph=None, on_progress=None: {
            "report": {
                "status": "partial",
                "ai_review_status": "partial",
                "summary": "Batch 1 ok.",
                "overall_risk": "medium",
                "static_findings": [],
                "ai_findings": [
                    {
                        "category": "bug",
                        "severity": "medium",
                        "confidence": 0.85,
                        "title": "Unchecked None",
                        "description": "Value may be None.",
                        "file_path": "app.py",
                        "line": 1,
                        "evidence": "x.strip()",
                        "recommendation": "Guard against None.",
                    }
                ],
                "errors": ["AI review failed (batch 2/2): 429 Too Many Requests"],
            }
        },
    )
    monkeypatch.setattr(repository_review_task, "update_state", lambda **kwargs: None)

    result = repository_review_task.apply(
        kwargs={
            "owner": "octocat",
            "repo_name": "demo",
            "branch": "main",
            "user_id": user.id,
        },
        task_id=task_id,
    ).get()

    assert result["status"] == "partial"

    with session_local() as db:
        job = db.query(BackgroundJob).filter_by(task_id=task_id).one()
        assert job.status == "FAILURE"
        assert job.review_id == result["review_id"]
        assert "AI review failed (batch 2/2)" in (job.error_message or "")

        review = db.get(Review, result["review_id"])
        assert review is not None
        assert review.status == "partial"
        assert db.query(Finding).filter_by(review_id=review.id).count() == 1


def test_complete_celery_repository_review_workflow_end_to_end(db_setup, monkeypatch):
    """Verify full Celery repository_review_task through real LangGraph + ESLint 10 + AI batches."""
    from langchain_core.runnables import RunnableLambda

    from app.agents.nodes import ai_reviewer, test_executor, test_generator
    from app.config import settings
    from app.schemas.agent import (
        AIReviewFinding,
        AIReviewResult,
        GeneratedTest,
        TestGenerationResult,
    )

    session_local, user = db_setup
    task_id = "repo-e2e-task-1"

    with session_local() as db:
        job_service.create_job(
            db,
            task_id=task_id,
            task_type="repository_review",
            user_id=user.id,
            payload={"owner": "octocat", "repo_name": "js-py-monorepo", "branch": "main"},
        )

    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9002,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )
    monkeypatch.setattr(github_services, "get_repo", lambda owner, repo_name: SimpleNamespace())
    monkeypatch.setattr(
        github_services,
        "get_branch",
        lambda repo, branch: SimpleNamespace(commit=SimpleNamespace(sha="cafebabe1234")),
    )
    monkeypatch.setattr(
        github_services,
        "get_source_file",
        lambda owner, repo_name, branch: [
            {
                "file_path": "packages/web/index.js",
                "language": "JavaScript",
                "content": "const x = 1;\neval('1+1');\n",
            },
            {
                "file_path": "packages/api/calc.py",
                "language": "Python",
                "content": "def add(a, b):\n    return a + b\n",
            },
        ],
    )

    class FakeWorkflowLLM:
        def with_structured_output(self, schema, *, method=None, strict=None, include_raw=False):
            def _invoke(_prompt_value):
                if schema.__name__ == "AIReviewResult" or schema is AIReviewResult:
                    return AIReviewResult(
                        summary="Reviewed batch.",
                        findings=[
                            AIReviewFinding(
                                category="security",
                                severity="high",
                                confidence=0.9,
                                title="Avoid eval",
                                description="eval executes arbitrary code.",
                                file_path="packages/web/index.js",
                                line=2,
                                evidence="eval('1+1')",
                                recommendation="Remove eval.",
                            )
                        ],
                        optimization_suggestions=[],
                        overall_risk="high",
                    )
                return TestGenerationResult(
                    generated_tests=[
                        GeneratedTest(
                            file_path="packages/api/calc.py",
                            framework="pytest",
                            test_name="test_add",
                            description="Test add.",
                            test_code="def test_add():\n    assert 1 + 2 == 3\n",
                        )
                    ]
                )

            return RunnableLambda(_invoke)

    monkeypatch.setattr(settings, "LLM_TPM_LIMIT", 8000)
    monkeypatch.setattr(ai_reviewer, "llm", FakeWorkflowLLM())
    monkeypatch.setattr(test_generator, "llm", FakeWorkflowLLM())
    monkeypatch.setattr(
        test_executor,
        "PythonDockerTestRunner",
        lambda: SimpleNamespace(
            run_tests=lambda files, generated_tests: {
                "status": "passed",
                "exit_code": 0,
                "duration_seconds": 0.25,
                "total_generated_tests": len(generated_tests),
            }
        ),
    )
    monkeypatch.setattr(repository_review_task, "update_state", lambda **kwargs: None)

    result = repository_review_task.apply(
        kwargs={
            "owner": "octocat",
            "repo_name": "js-py-monorepo",
            "branch": "main",
            "user_id": user.id,
        },
        task_id=task_id,
    ).get()

    assert result["status"] == "completed"
    with session_local() as db:
        job = db.query(BackgroundJob).filter_by(task_id=task_id).one()
        assert job.status == "SUCCESS"
        review = db.get(Review, result["review_id"])
        assert review is not None
        assert review.status == "completed"
        findings = db.query(Finding).filter_by(review_id=review.id).all()
        assert any(f.tool == "eslint" and f.rule_id == "no-eval" for f in findings)
        assert any(f.source == "ai" and f.file_path == "packages/web/index.js" and f.line == 2 for f in findings)
