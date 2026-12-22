import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models import (
    Finding,
    PullRequest,
    Repository,
    Review,
    ReviewComment,
    TestExecution,
    User,
)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = session_local()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def test_all_expected_tables_and_columns_registered():
    expected_tables = {
        "users",
        "repositories",
        "pull_requests",
        "reviews",
        "findings",
        "review_comments",
        "test_executions",
    }
    assert expected_tables.issubset(set(Base.metadata.tables.keys()))

    assert {"id", "github_user_id", "username", "created_at"}.issubset(
        Base.metadata.tables["users"].columns.keys()
    )
    assert {
        "id",
        "user_id",
        "github_repo_id",
        "name",
        "full_name",
        "html_url",
        "created_at",
    }.issubset(Base.metadata.tables["repositories"].columns.keys())
    assert {
        "id",
        "repository_id",
        "number",
        "title",
        "state",
        "base_branch",
        "head_branch",
        "head_sha",
        "html_url",
        "created_at",
    }.issubset(Base.metadata.tables["pull_requests"].columns.keys())
    assert {
        "id",
        "pull_request_id",
        "head_sha",
        "status",
        "overall_risk",
        "summary",
        "report",
        "github_review_id",
        "github_review_url",
        "published_at",
        "created_at",
    }.issubset(Base.metadata.tables["reviews"].columns.keys())
    assert {
        "id",
        "review_id",
        "source",
        "tool",
        "rule_id",
        "file_path",
        "category",
        "severity",
        "title",
        "description",
        "line",
        "confidence",
        "recommendation",
    }.issubset(Base.metadata.tables["findings"].columns.keys())


def test_model_relationships_constraints_and_cascades(db_session):
    user = User(github_user_id=123456789012, username="octocat")
    db_session.add(user)
    db_session.flush()

    repo = Repository(
        user_id=user.id,
        github_repo_id=987654321098,
        name="demo",
        full_name="octocat/demo",
        html_url="https://github.com/octocat/demo",
    )
    db_session.add(repo)
    db_session.flush()

    pr = PullRequest(
        repository_id=repo.id,
        number=1,
        title="Add feature",
        state="open",
        base_branch="main",
        head_branch="feat/test",
        head_sha="abc1234",
        html_url="https://github.com/octocat/demo/pull/1",
    )
    db_session.add(pr)
    db_session.flush()

    review = Review(
        pull_request_id=pr.id,
        head_sha="abc1234",
        status="completed",
        overall_risk="low",
        summary="Looks good",
        report={"summary": "Looks good"},
        github_review_id=2500000001,
    )
    db_session.add(review)
    db_session.flush()

    db_session.add(
        Finding(
            review_id=review.id,
            source="static",
            tool="ruff",
            rule_id="F401",
            file_path="app/main.py",
            category="code_quality",
            severity="low",
            title="F401",
            description="Unused import",
            line=1,
        )
    )
    db_session.add(
        ReviewComment(
            review_id=review.id,
            file_path="app/main.py",
            line=1,
            severity="low",
            body="Remove unused import",
            github_comment_id=3500000001,
        )
    )
    db_session.add(
        TestExecution(
            review_id=review.id,
            framework="pytest",
            status="passed",
            duration_seconds=1.25,
            results={"status": "passed", "exit_code": 0},
        )
    )
    db_session.commit()

    assert user.created_at is not None
    assert repo.created_at is not None
    assert pr.created_at is not None
    assert review.created_at is not None
    assert len(review.findings) == 1
    assert len(review.comments) == 1
    assert len(review.test_executions) == 1

    # Duplicate PR number in same repo should violate uq_repository_pr_number.
    db_session.add(
        PullRequest(
            repository_id=repo.id,
            number=1,
            title="Duplicate",
            state="open",
            base_branch="main",
            head_branch="feat/dup",
            head_sha="def5678",
            html_url="https://github.com/octocat/demo/pull/1",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Cascade delete user -> repo -> pr -> review -> children.
    db_session.delete(user)
    db_session.commit()

    assert db_session.query(Repository).count() == 0
    assert db_session.query(PullRequest).count() == 0
    assert db_session.query(Review).count() == 0
    assert db_session.query(Finding).count() == 0
    assert db_session.query(ReviewComment).count() == 0
    assert db_session.query(TestExecution).count() == 0


def test_alembic_migration_chain_has_single_head():
    alembic_cfg = Config("alembic.ini")
    script = ScriptDirectory.from_config(alembic_cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    revisions = [rev.revision for rev in script.walk_revisions()]
    assert revisions[:8] == ["8b4d6f1a2c50", "7a3c5e9b1d40", "6f2b9d1c8e30", "5e1a8c4b9d22", "4d9f2b8e6c10", "3c8e1a9d4f21", "2a9d4e7f1b03", "0fc8f7dd4fa0"]


def test_postgres_tables_match_metadata_when_migrated():
    from app.database.session import engine

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    expected = {
        "users",
        "repositories",
        "pull_requests",
        "reviews",
        "findings",
        "review_comments",
        "test_executions",
        "alembic_version",
    }
    assert expected.issubset(tables)
