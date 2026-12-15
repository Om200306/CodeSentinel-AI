import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models import BackgroundJob, Repository, Review, User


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


def test_background_job_model_and_active_dedup_constraint(db_session):
    user = User(github_user_id=101, username="alice")
    db_session.add(user)
    db_session.flush()

    repo = Repository(
        user_id=user.id,
        github_repo_id=5001,
        name="demo",
        full_name="alice/demo",
        html_url="https://github.com/alice/demo",
    )
    db_session.add(repo)
    db_session.flush()

    job1 = BackgroundJob(
        task_id="task-uuid-1",
        task_type="pull_request_review",
        user_id=user.id,
        repository_id=repo.id,
        dedup_key="pr_review:101:alice/demo:1",
        status="PENDING",
        current_stage="Initializing review",
        progress=0,
        payload={"owner": "alice", "repo_name": "demo", "pull_number": 1},
    )
    db_session.add(job1)
    db_session.commit()

    # Active duplicate dedup_key must raise IntegrityError.
    job_dup = BackgroundJob(
        task_id="task-uuid-2",
        task_type="pull_request_review",
        user_id=user.id,
        repository_id=repo.id,
        dedup_key="pr_review:101:alice/demo:1",
        status="PROGRESS",
        payload={"owner": "alice", "repo_name": "demo", "pull_number": 1},
    )
    db_session.add(job_dup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Once job1 finishes, a new job with the same dedup_key is allowed.
    job1.status = "SUCCESS"
    db_session.commit()

    job2 = BackgroundJob(
        task_id="task-uuid-3",
        task_type="pull_request_review",
        user_id=user.id,
        repository_id=repo.id,
        dedup_key="pr_review:101:alice/demo:1",
        status="PENDING",
        payload={"owner": "alice", "repo_name": "demo", "pull_number": 1},
    )
    db_session.add(job2)
    db_session.commit()
    assert job2.id is not None


def test_repository_level_review_allowed_without_pull_request(db_session):
    user = User(github_user_id=202, username="bob")
    db_session.add(user)
    db_session.flush()

    repo = Repository(
        user_id=user.id,
        github_repo_id=6002,
        name="app",
        full_name="bob/app",
        html_url="https://github.com/bob/app",
    )
    db_session.add(repo)
    db_session.flush()

    review = Review(
        pull_request_id=None,
        repository_id=repo.id,
        review_type="repository",
        branch="main",
        head_sha="main",
        status="completed",
        overall_risk="low",
        summary="Clean repo",
        report={"summary": "Clean repo"},
    )
    db_session.add(review)
    db_session.commit()

    assert review.id is not None
    assert review.pull_request_id is None
    assert review.repository_id == repo.id
    assert review.review_type == "repository"


def test_alembic_migration_chain_includes_phase11():
    alembic_cfg = Config("alembic.ini")
    script = ScriptDirectory.from_config(alembic_cfg)
    assert len(script.get_heads()) == 1
    revisions = [rev.revision for rev in script.walk_revisions()]
    assert {"3c8e1a9d4f21", "2a9d4e7f1b03", "0fc8f7dd4fa0"}.issubset(set(revisions))
