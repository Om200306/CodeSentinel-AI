import pytest
from fastapi.testclient import TestClient
from github.GithubException import GithubException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import Repository, User
from app.services.auth_service import auth_service
from app.services.github_service import github_services
from app.services.review_history_service import review_history_service


@pytest.fixture
def client_and_db(monkeypatch):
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

    db = session_local()
    try:
        with TestClient(app) as client:
            client.headers.update({"Authorization": "Bearer ghp_test_alice_token"})
            yield client, db
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def _seed_sample_review(db):
    alice = User(github_user_id=101, username="alice")
    bob = User(github_user_id=202, username="bob")
    db.add_all([alice, bob])
    db.flush()

    alice_repo = Repository(
        user_id=alice.id,
        github_repo_id=5001,
        name="demo",
        full_name="alice/demo",
        html_url="https://github.com/alice/demo",
    )
    bob_repo = Repository(
        user_id=bob.id,
        github_repo_id=5002,
        name="secret",
        full_name="bob/secret",
        html_url="https://github.com/bob/secret",
    )
    db.add_all([alice_repo, bob_repo])
    db.commit()

    saved = review_history_service.save_review(
        db=db,
        pr_data={
            "github_repo_id": 5001,
            "pull_number": 10,
            "title": "Add auth",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/auth",
            "head_sha": "abcdef1234",
            "html_url": "https://github.com/alice/demo/pull/10",
        },
        report={
            "summary": "Review summary",
            "overall_risk": "medium",
            "static_findings": [
                {
                    "tool": "bandit",
                    "rule_id": "B101",
                    "severity": "LOW",
                    "message": "Use of assert detected.",
                    "file_path": "app/auth.py",
                    "line": 5,
                    "category": "security",
                    "suggestion": "Replace assert with explicit check.",
                }
            ],
            "ai_findings": [
                {
                    "category": "bug",
                    "severity": "high",
                    "confidence": 0.9,
                    "title": "Null token unhandled",
                    "description": "Missing empty-token guard.",
                    "file_path": "app/auth.py",
                    "line": 12,
                    "evidence": "token.strip()",
                    "recommendation": "Check token is not None.",
                }
            ],
            "test_execution_results": {
                "status": "passed",
                "exit_code": 0,
                "duration_seconds": 1.1,
            },
        },
        review_comments=[
            {
                "file_path": "app/auth.py",
                "line": 12,
                "severity": "high",
                "body": "Check token is not None.",
            }
        ],
        repository=alice_repo,
    )

    bob_saved = review_history_service.save_review(
        db=db,
        pr_data={
            "github_repo_id": 5002,
            "pull_number": 1,
            "title": "Private PR",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/private",
            "head_sha": "9999999",
        },
        report={"summary": "Bob private review", "overall_risk": "low"},
        review_comments=[],
        repository=bob_repo,
    )

    return alice_repo, bob_repo, saved, bob_saved


def test_history_endpoints_return_paginated_and_complete_details(client_and_db):
    client, db = client_and_db
    alice_repo, _bob_repo, saved, _bob_saved = _seed_sample_review(db)

    repos_resp = client.get("/history/repositories?limit=10&offset=0")
    assert repos_resp.status_code == 200
    repos_body = repos_resp.json()
    assert repos_body["total"] == 1
    assert len(repos_body["items"]) == 1
    assert repos_body["items"][0]["full_name"] == "alice/demo"

    prs_resp = client.get(f"/history/pull-requests/{alice_repo.id}")
    assert prs_resp.status_code == 200
    prs_body = prs_resp.json()
    assert prs_body["total"] == 1
    assert prs_body["items"][0]["number"] == 10

    reviews_resp = client.get(f"/history/reviews/{saved['pull_request_id']}")
    assert reviews_resp.status_code == 200
    reviews_body = reviews_resp.json()
    assert reviews_body["total"] == 1
    assert reviews_body["items"][0]["id"] == saved["review_id"]

    detail_resp = client.get(f"/history/review/{saved['review_id']}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["id"] == saved["review_id"]
    assert detail["overall_risk"] == "medium"
    assert len(detail["static_findings"]) == 1
    assert detail["static_findings"][0]["tool"] == "bandit"
    assert len(detail["ai_findings"]) == 1
    assert detail["ai_findings"][0]["title"] == "Null token unhandled"
    assert len(detail["review_comments"]) == 1
    assert len(detail["test_executions"]) == 1
    assert detail["test_executions"][0]["status"] == "passed"
    assert detail["report"]["summary"] == "Review summary"


def test_history_endpoints_enforce_ownership_not_found_and_auth(
    client_and_db,
    monkeypatch,
):
    client, db = client_and_db
    _alice_repo, bob_repo, _saved, bob_saved = _seed_sample_review(db)

    # Bob's resources must return 403 to Alice.
    assert client.get(f"/history/pull-requests/{bob_repo.id}").status_code == 403
    assert client.get(f"/history/reviews/{bob_saved['pull_request_id']}").status_code == 403
    assert client.get(f"/history/review/{bob_saved['review_id']}").status_code == 403

    # Non-existent resources return 404.
    assert client.get("/history/pull-requests/99999").status_code == 404
    assert client.get("/history/reviews/99999").status_code == 404
    assert client.get("/history/review/99999").status_code == 404

    # Invalid bearer token returns 401.
    def _reject_token(_token):
        raise GithubException(status=401, data={"message": "Bad credentials"}, headers={})

    monkeypatch.setattr(github_services, "get_user_by_token", _reject_token)
    unauth = client.get(
        "/history/repositories",
        headers={"Authorization": "Bearer invalid-token"},
    )
    assert unauth.status_code == 401
