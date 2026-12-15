import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import github as github_routes
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import Review
from app.services.github_service import github_services


@pytest.fixture
def workflow_client(monkeypatch):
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
        lambda _token: {"github_user_id": 777, "username": "octocat"},
    )
    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 8888,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "description": "Test repo",
            "language": "Python",
            "private": False,
            "default_branch": "main",
            "stars": 5,
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )

    db = session_local()
    try:
        with TestClient(app) as client:
            client.headers.update({"Authorization": "Bearer ghp_test_octocat_token"})
            yield client, db
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_pr_review_persists_history_without_auto_publishing_then_publish_updates_record(
    workflow_client,
    monkeypatch,
):
    client, db = workflow_client
    publish_calls = {"count": 0}

    monkeypatch.setattr(
        github_routes,
        "fetch_pr",
        lambda owner, repo_name, pull_number: {
            "github_repo_id": 8888,
            "owner": owner,
            "repo_name": repo_name,
            "pull_number": pull_number,
            "title": "Improve math helper",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/math",
            "base_sha": "0000000",
            "head_sha": "abc1234def567",
            "html_url": f"https://github.com/{owner}/{repo_name}/pull/{pull_number}",
            "changed_files": [
                {
                    "filename": "math_utils.py",
                    "status": "modified",
                    "additions": 3,
                    "deletions": 1,
                    "changes": 4,
                    "patch": "@@ -1 +1,3 @@\n+def div(a, b):\n+    return a / b",
                    "content": "def div(a, b):\n    return a / b\n",
                }
            ],
        },
    )

    monkeypatch.setattr(
        github_routes.analysis_service,
        "analyze_pull_request",
        lambda _pr_data: {
            "message": "PR analysis completed.",
            "review_comments": [
                {
                    "file_path": "math_utils.py",
                    "line": 2,
                    "side": "RIGHT",
                    "severity": "high",
                    "title": "Division by zero",
                    "body": "**Division by zero**\n\nValidate denominator.",
                    "suggestion": "Check b != 0.",
                }
            ],
            "report": {
                "total_files": 1,
                "total_findings": 2,
                "summary": "1 static and 1 AI finding.",
                "overall_risk": "high",
                "static_findings": [
                    {
                        "tool": "ruff",
                        "rule_id": "F401",
                        "severity": "LOW",
                        "message": "Unused import",
                        "file_path": "math_utils.py",
                        "line": 1,
                        "category": "code_quality",
                        "suggestion": None,
                    }
                ],
                "ai_findings": [
                    {
                        "category": "bug",
                        "severity": "high",
                        "confidence": 0.95,
                        "title": "Division by zero",
                        "description": "Denominator is unchecked.",
                        "file_path": "math_utils.py",
                        "line": 2,
                        "evidence": "return a / b",
                        "recommendation": "Check b != 0.",
                    }
                ],
                "generated_tests": [
                    {
                        "file_path": "math_utils.py",
                        "framework": "pytest",
                        "test_name": "test_div",
                        "description": "Test div",
                        "test_code": "def test_div(): assert True",
                    }
                ],
                "test_execution_results": {
                    "status": "passed",
                    "exit_code": 0,
                    "duration_seconds": 0.42,
                    "total_generated_tests": 1,
                },
            },
        },
    )

    def _fake_publish_review(**kwargs):
        publish_calls["count"] += 1
        return {
            "review_id": 2700000999,
            "review_url": "https://github.com/octocat/demo/pull/42#pullrequestreview-2700000999",
            "state": "COMMENTED",
            "submitted_at": "2026-12-10T12:00:00Z",
        }

    monkeypatch.setattr(github_routes, "publish_review", _fake_publish_review)

    # 1. Run PR review: should save to DB and NOT publish to GitHub automatically.
    review_resp = client.post(
        "/github/pull-request/review",
        json={"owner": "octocat", "repo_name": "demo", "pull_number": 42},
    )
    assert review_resp.status_code == 200
    body = review_resp.json()
    saved_review_id = body["review_id"]
    assert isinstance(saved_review_id, int)
    assert body["head_sha"] == "abc1234def567"
    assert publish_calls["count"] == 0

    saved_row = db.get(Review, saved_review_id)
    assert saved_row is not None
    assert saved_row.status == "completed"
    assert saved_row.github_review_id is None

    # 2. Retrieve via /history/review/{review_id}.
    history_resp = client.get(f"/history/review/{saved_review_id}")
    assert history_resp.status_code == 200
    history_data = history_resp.json()
    assert history_data["status"] == "completed"
    assert len(history_data["static_findings"]) == 1
    assert len(history_data["ai_findings"]) == 1
    assert len(history_data["review_comments"]) == 1
    assert history_data["review_comments"][0]["status"] == "draft"
    assert len(history_data["test_executions"]) == 1

    # 3. Publish after human approval: updates DB status and github_review_id.
    pub_resp = client.post(
        "/github/pull-request/publish-review",
        json={
            "owner": "octocat",
            "repo_name": "demo",
            "pull_number": 42,
            "event": "COMMENT",
            "body": "Please fix division by zero.",
            "comments": [
                {
                    "file_path": "math_utils.py",
                    "line": 2,
                    "side": "RIGHT",
                    "severity": "high",
                    "title": "Division by zero",
                    "body": "Check b != 0.",
                }
            ],
            "head_sha": "abc1234def567",
            "db_review_id": saved_review_id,
        },
    )
    assert pub_resp.status_code == 200
    pub_body = pub_resp.json()
    assert pub_body["review_id"] == 2700000999
    assert pub_body["db_review_id"] == saved_review_id
    assert pub_body["db_status"] == "published"
    assert publish_calls["count"] == 1

    # 4. Verify updated state through /history/review/{review_id}.
    after_resp = client.get(f"/history/review/{saved_review_id}")
    assert after_resp.status_code == 200
    after_data = after_resp.json()
    assert after_data["status"] == "published"
    assert after_data["github_review_id"] == 2700000999
    assert after_data["published_at"] is not None
    assert after_data["review_comments"][0]["status"] == "published"
