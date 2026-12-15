import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models import Repository, User
from app.services.job_service import JobService
from app.services.review_history_service import ReviewHistoryService


@pytest.fixture
def db_session():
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
    session = session_local()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def test_job_lifecycle_deduplication_and_filtering(db_session):
    service = JobService()
    user = User(github_user_id=101, username="alice")
    other = User(github_user_id=202, username="bob")
    db_session.add_all([user, other])
    db_session.commit()

    dedup = service.build_dedup_key(
        "pull_request_review",
        user.id,
        "Alice",
        "Demo",
        pull_number=12,
    )
    job, created = service.create_job(
        db_session,
        task_id="task-1",
        task_type="pull_request_review",
        user_id=user.id,
        payload={"owner": "Alice", "repo_name": "Demo", "pull_number": 12},
        dedup_key=dedup,
    )
    assert created is True
    assert job.status == "PENDING"
    assert job.progress == 0

    # Duplicate active request returns the same job without creating a second row.
    dup_job, dup_created = service.create_job(
        db_session,
        task_id="task-2",
        task_type="pull_request_review",
        user_id=user.id,
        payload={"owner": "Alice", "repo_name": "Demo", "pull_number": 12},
        dedup_key=dedup,
    )
    assert dup_created is False
    assert dup_job.id == job.id

    service.mark_started(db_session, "task-1")
    assert job.status == "STARTED"
    assert job.started_at is not None

    service.update_progress(db_session, "task-1", stage="Running AI review")
    assert job.status == "PROGRESS"
    assert job.progress == 55

    service.mark_retry(
        db_session,
        "task-1",
        stage="Fetching pull request changes",
        error_message="Temporary rate limit",
    )
    assert job.status == "RETRY"
    assert "Temporary rate limit" in (job.error_message or "")

    service.mark_success(
        db_session,
        "task-1",
        result={"status": "completed"},
    )
    assert job.status == "SUCCESS"
    assert job.progress == 100
    assert job.completed_at is not None
    assert job.error_message is None

    # Ownership & filtering checks.
    with pytest.raises(PermissionError):
        service.get_job_by_task_id(db_session, "task-1", user_id=other.id)

    with pytest.raises(LookupError):
        service.get_job_by_task_id(db_session, "does-not-exist", user_id=user.id)

    items, total = service.list_jobs(
        db_session,
        user_id=user.id,
        status="SUCCESS",
        task_type="pull_request_review",
    )
    assert total == 1
    assert items[0].task_id == "task-1"


def test_job_failure_and_repository_review_persistence(db_session):
    job_svc = JobService()
    history_svc = ReviewHistoryService()

    user = User(github_user_id=303, username="carol")
    db_session.add(user)
    db_session.flush()

    repo = Repository(
        user_id=user.id,
        github_repo_id=7001,
        name="core",
        full_name="carol/core",
        html_url="https://github.com/carol/core",
    )
    db_session.add(repo)
    db_session.commit()

    saved = history_svc.save_repository_review(
        db=db_session,
        repository=repo,
        branch="main",
        commit_sha="deadbeef1234",
        report={
            "summary": "Repository review clean",
            "overall_risk": "low",
            "static_findings": [],
            "ai_findings": [],
            "test_execution_results": {"status": "skipped", "reason": "No Python tests"},
        },
    )
    detail = history_svc.get_review_detail(db_session, saved["review_id"], user_id=user.id)
    assert detail.review_type == "repository"
    assert detail.branch == "main"
    assert detail.pull_request is None

    job, _ = job_svc.create_job(
        db_session,
        task_id="task-fail",
        task_type="repository_review",
        user_id=user.id,
        payload={"owner": "carol", "repo_name": "core", "branch": "main"},
    )
    job_svc.mark_failure(
        db_session,
        "task-fail",
        error_message="Invalid repository",
        stage="Fetching repository data",
    )
    assert job.status == "FAILURE"
    assert job.completed_at is not None
    assert job.error_message == "Invalid repository"
