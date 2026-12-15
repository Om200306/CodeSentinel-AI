from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import jobs as jobs_route
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import BackgroundJob, Repository, User
from app.services.github_service import github_services
from app.services.job_service import job_service
from app.services.review_history_service import review_history_service


@pytest.fixture
def jobs_client(monkeypatch):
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
    monkeypatch.setattr(
        github_services,
        "get_user_by_token",
        lambda _token: {"github_user_id": 101, "username": "alice"},
    )
    monkeypatch.setattr(
        jobs_route,
        "AsyncResult",
        lambda task_id, app=None: SimpleNamespace(state="PENDING", info=None),
    )

    db = session_local()
    try:
        with TestClient(app) as client:
            client.headers.update({"Authorization": "Bearer ghp_test_alice_token"})
            yield client, db
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_submit_repository_and_pr_review_jobs_with_deduplication(jobs_client, monkeypatch):
    client, _db = jobs_client
    dispatched: list[tuple[str, dict, str]] = []

    monkeypatch.setattr(
        jobs_route.repository_review_task,
        "apply_async",
        lambda *, kwargs, task_id: dispatched.append(("repository_review", kwargs, task_id)),
    )
    monkeypatch.setattr(
        jobs_route.pull_request_review_task,
        "apply_async",
        lambda *, kwargs, task_id: dispatched.append(("pull_request_review", kwargs, task_id)),
    )

    # 1. Submit repository review
    r1 = client.post(
        "/jobs/repository-review",
        json={"owner": "alice", "repo_name": "demo", "branch": "main"},
    )
    assert r1.status_code == 202
    b1 = r1.json()
    assert b1["status"] == "PENDING"
    assert b1["task_type"] == "repository_review"
    assert b1["deduplicated"] is False
    assert len(dispatched) == 1

    # Duplicate active request returns same job_id without re-enqueuing.
    r1_dup = client.post(
        "/jobs/repository-review",
        json={"owner": "Alice", "repo_name": "Demo", "branch": "main"},
    )
    assert r1_dup.status_code == 202
    assert r1_dup.json()["job_id"] == b1["job_id"]
    assert r1_dup.json()["deduplicated"] is True
    assert len(dispatched) == 1

    # 2. Submit pull request review
    r2 = client.post(
        "/jobs/pull-request-review",
        json={"owner": "alice", "repo_name": "demo", "pull_number": 5},
    )
    assert r2.status_code == 202
    b2 = r2.json()
    assert b2["status"] == "PENDING"
    assert b2["task_type"] == "pull_request_review"
    assert b2["deduplicated"] is False
    assert len(dispatched) == 2

    # 3. List jobs with filters & pagination
    list_all = client.get("/jobs?limit=10&offset=0")
    assert list_all.status_code == 200
    assert list_all.json()["total"] == 2

    list_pr = client.get("/jobs?status=PENDING&task_type=pull_request_review")
    assert list_pr.status_code == 200
    assert list_pr.json()["total"] == 1
    assert list_pr.json()["items"][0]["job_id"] == b2["job_id"]

    assert client.get("/jobs?status=INVALID").status_code == 400


def test_submit_job_handles_broker_failure_without_orphan_pending(jobs_client, monkeypatch):
    client, db = jobs_client

    def _fail_enqueue(*_args, **_kwargs):
        raise RuntimeError("Redis connection refused")

    monkeypatch.setattr(jobs_route.repository_review_task, "apply_async", _fail_enqueue)

    resp = client.post(
        "/jobs/repository-review",
        json={"owner": "alice", "repo_name": "demo", "branch": "main"},
    )
    assert resp.status_code == 503

    job = db.query(BackgroundJob).one()
    assert job.status == "FAILURE"


def test_get_job_status_result_and_ownership(jobs_client, monkeypatch):
    client, db = jobs_client

    # Register Alice via GET /jobs so user exists, then create Bob & seed jobs.
    assert client.get("/jobs").status_code == 200
    alice = db.query(User).filter_by(github_user_id=101).one()

    bob = User(github_user_id=202, username="bob")
    db.add(bob)
    db.flush()

    repo = Repository(
        user_id=alice.id,
        github_repo_id=5001,
        name="demo",
        full_name="alice/demo",
        html_url="https://github.com/alice/demo",
    )
    db.add(repo)
    db.commit()

    # Running job -> GET /jobs/{id} shows PROGRESS, GET /jobs/{id}/result returns 202.
    job_service.create_job(
        db,
        task_id="job-running",
        task_type="repository_review",
        user_id=alice.id,
        payload={"owner": "alice", "repo_name": "demo", "branch": "main"},
    )
    job_service.update_progress(db, "job-running", stage="Running AI review")

    status_resp = client.get("/jobs/job-running")
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "PROGRESS"
    assert status_resp.json()["progress"] == 55

    running_result = client.get("/jobs/job-running/result")
    assert running_result.status_code == 202
    assert running_result.json()["status"] == "PROGRESS"

    # Completed job -> GET /jobs/{id}/result returns 200 with full review detail.
    saved = review_history_service.save_repository_review(
        db=db,
        repository=repo,
        branch="main",
        commit_sha="abc123",
        report={
            "summary": "All good",
            "overall_risk": "low",
            "static_findings": [],
            "ai_findings": [],
        },
    )
    job_service.create_job(
        db,
        task_id="job-done",
        task_type="repository_review",
        user_id=alice.id,
        payload={"owner": "alice", "repo_name": "demo", "branch": "dev"},
    )
    job_service.mark_success(
        db,
        "job-done",
        review_id=saved["review_id"],
        repository_id=repo.id,
        result={"review_id": saved["review_id"]},
    )

    done_result = client.get("/jobs/job-done/result")
    assert done_result.status_code == 200
    done_body = done_result.json()
    assert done_body["status"] == "SUCCESS"
    assert done_body["review_id"] == saved["review_id"]
    assert done_body["review"]["summary"] == "All good"
    assert done_body["review"]["review_type"] == "repository"

    # Failed job -> GET /jobs/{id}/result returns 200 with FAILURE & error_message.
    job_service.create_job(
        db,
        task_id="job-failed",
        task_type="pull_request_review",
        user_id=alice.id,
        payload={"owner": "alice", "repo_name": "demo", "pull_number": 99},
    )
    job_service.mark_failure(db, "job-failed", error_message="PR not found")

    fail_result = client.get("/jobs/job-failed/result")
    assert fail_result.status_code == 200
    assert fail_result.json()["status"] == "FAILURE"
    assert fail_result.json()["error_message"] == "PR not found"

    # Ownership & 404 checks.
    job_service.create_job(
        db,
        task_id="bob-job",
        task_type="repository_review",
        user_id=bob.id,
        payload={"owner": "bob", "repo_name": "secret", "branch": "main"},
    )
    assert client.get("/jobs/bob-job").status_code == 403
    assert client.get("/jobs/bob-job/result").status_code == 403
    assert client.get("/jobs/unknown-id").status_code == 404
    assert client.get("/jobs/unknown-id/result").status_code == 404
