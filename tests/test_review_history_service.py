import pytest
from sqlalchemy import create_engine, event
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


@pytest.fixture
def sample_repo(db_session):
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
    db_session.commit()
    db_session.refresh(repo)
    return repo


def test_save_review_persists_pr_findings_comments_and_tests(db_session, sample_repo):
    service = ReviewHistoryService()

    pr_data = {
        "github_repo_id": 5001,
        "owner": "alice",
        "repo_name": "demo",
        "pull_number": 12,
        "title": "Fix bug in calculator",
        "state": "open",
        "base_branch": "main",
        "head_branch": "fix/calc",
        "head_sha": "1111111abcdef",
        "html_url": "https://github.com/alice/demo/pull/12",
    }

    report = {
        "summary": "Found one static issue and one AI bug.",
        "overall_risk": "medium",
        "static_findings": [
            {
                "tool": "ruff",
                "rule_id": "F401",
                "severity": "LOW",
                "message": "`os` imported but unused",
                "file_path": "app/calc.py",
                "line": 1,
                "column": 8,
                "category": "code_quality",
                "suggestion": "Remove unused import `os`",
            }
        ],
        "ai_findings": [
            {
                "category": "bug",
                "severity": "high",
                "confidence": 0.92,
                "title": "ZeroDivisionError risk",
                "description": "Denominator is not checked.",
                "file_path": "app/calc.py",
                "line": 10,
                "evidence": "return a / b",
                "recommendation": "Guard against b == 0.",
            }
        ],
        "generated_tests": [
            {
                "file_path": "app/calc.py",
                "framework": "pytest",
                "test_name": "test_div",
                "description": "Tests divide",
                "test_code": "def test_div(): assert True",
            }
        ],
        "test_execution_results": {
            "status": "passed",
            "exit_code": 0,
            "stdout": "1 passed",
            "stderr": "",
            "duration_seconds": 0.85,
            "total_generated_tests": 1,
        },
    }

    review_comments = [
        {
            "file_path": "app/calc.py",
            "line": 10,
            "side": "RIGHT",
            "severity": "high",
            "title": "ZeroDivisionError risk",
            "body": "**ZeroDivisionError risk**\n\nDenominator is not checked.",
        }
    ]

    result = service.save_review(
        db=db_session,
        pr_data=pr_data,
        report=report,
        review_comments=review_comments,
        repository=sample_repo,
    )

    assert result["status"] == "completed"
    assert db_session.query(PullRequest).count() == 1
    assert db_session.query(Review).count() == 1

    findings = db_session.query(Finding).order_by(Finding.id).all()
    assert len(findings) == 2

    static_f, ai_f = findings
    assert static_f.source == "static"
    assert static_f.tool == "ruff"
    assert static_f.rule_id == "F401"
    assert static_f.severity == "low"
    assert static_f.title == "[ruff] F401"
    assert static_f.description == "`os` imported but unused"
    assert static_f.recommendation == "Remove unused import `os`"

    assert ai_f.source == "ai"
    assert ai_f.severity == "high"
    assert ai_f.title == "ZeroDivisionError risk"
    assert ai_f.confidence == 0.92

    comment = db_session.query(ReviewComment).one()
    assert comment.status == "draft"
    assert comment.line == 10

    execution = db_session.query(TestExecution).one()
    assert execution.framework == "pytest"
    assert execution.status == "passed"
    assert execution.duration_seconds == 0.85


def test_save_review_rolls_back_on_error(db_session, sample_repo, monkeypatch):
    service = ReviewHistoryService()

    def _fail_commit():
        raise RuntimeError("db write failed")

    monkeypatch.setattr(db_session, "commit", _fail_commit)

    with pytest.raises(RuntimeError, match="db write failed"):
        service.save_review(
            db=db_session,
            pr_data={
                "github_repo_id": 5001,
                "pull_number": 99,
                "title": "Will fail",
                "state": "open",
                "base_branch": "main",
                "head_branch": "feat/fail",
                "head_sha": "deadbeef",
            },
            report={"summary": "s", "overall_risk": "low"},
            review_comments=[],
            repository=sample_repo,
        )

    assert db_session.query(PullRequest).count() == 0
    assert db_session.query(Review).count() == 0


def test_mark_review_published_updates_status_and_github_review_id(
    db_session,
    sample_repo,
):
    service = ReviewHistoryService()
    saved = service.save_review(
        db=db_session,
        pr_data={
            "github_repo_id": 5001,
            "pull_number": 7,
            "title": "PR 7",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/7",
            "head_sha": "abc1234",
        },
        report={"summary": "ok", "overall_risk": "low"},
        review_comments=[
            {
                "file_path": "a.py",
                "line": 3,
                "severity": "low",
                "body": "Nitpick",
            }
        ],
        repository=sample_repo,
    )

    updated = service.mark_review_published(
        db=db_session,
        github_review_id=2600000123,
        review_url="https://github.com/alice/demo/pull/7#pullrequestreview-2600000123",
        repository_id=sample_repo.id,
        pull_number=7,
        head_sha="abc1234",
        mark_comments_published=True,
    )

    assert updated.id == saved["review_id"]
    assert updated.status == "published"
    assert updated.github_review_id == 2600000123
    assert updated.published_at is not None
    assert updated.comments[0].status == "published"


def test_history_queries_enforce_pagination_and_ownership(db_session, sample_repo):
    service = ReviewHistoryService()
    other_user = User(github_user_id=202, username="bob")
    db_session.add(other_user)
    db_session.commit()

    for sha in ("sha1111", "sha2222", "sha3333"):
        service.save_review(
            db=db_session,
            pr_data={
                "github_repo_id": 5001,
                "pull_number": 5,
                "title": "PR 5",
                "state": "open",
                "base_branch": "main",
                "head_branch": "feat/5",
                "head_sha": sha,
            },
            report={"summary": f"review {sha}", "overall_risk": "low"},
            review_comments=[],
            repository=sample_repo,
        )

    repos, repo_total = service.list_repositories(db_session, user_id=sample_repo.user_id)
    assert repo_total == 1
    assert len(repos) == 1

    prs, pr_total = service.list_pull_requests(
        db_session,
        repository_id=sample_repo.id,
        user_id=sample_repo.user_id,
    )
    assert pr_total == 1
    pr_id = prs[0].id

    reviews_page1, total_reviews = service.list_reviews(
        db_session,
        pull_request_id=pr_id,
        user_id=sample_repo.user_id,
        limit=2,
        offset=0,
    )
    assert total_reviews == 3
    assert [r.head_sha for r in reviews_page1] == ["sha3333", "sha2222"]

    detail = service.get_review_detail(
        db_session,
        review_id=reviews_page1[0].id,
        user_id=sample_repo.user_id,
    )
    assert detail.head_sha == "sha3333"

    with pytest.raises(PermissionError):
        service.list_pull_requests(
            db_session,
            repository_id=sample_repo.id,
            user_id=other_user.id,
        )

    with pytest.raises(PermissionError):
        service.get_review_detail(
            db_session,
            review_id=reviews_page1[0].id,
            user_id=other_user.id,
        )

    with pytest.raises(LookupError):
        service.get_review_detail(
            db_session,
            review_id=999999,
            user_id=sample_repo.user_id,
        )
