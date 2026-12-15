import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.services.github_service import github_services
from app.services.review_history_service import review_history_service


@pytest.fixture
def api_client(monkeypatch):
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


def test_cors_preflight_allows_frontend_origin(api_client):
    client, _db = api_client
    resp = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_register_repository_dashboard_reviews_and_github_pulls(api_client, monkeypatch):
    client, db = api_client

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

    # 1. Register repository via POST /history/repositories
    reg_resp = client.post(
        "/history/repositories",
        json={"owner": "alice", "repo_name": "demo"},
    )
    assert reg_resp.status_code == 200
    repo_body = reg_resp.json()
    assert repo_body["full_name"] == "alice/demo"
    assert repo_body["pull_request_count"] == 0
    repo_id = repo_body["id"]

    # Seed one PR review with critical + low findings and a passed test execution
    from app.models import Repository

    repo_orm = db.get(Repository, repo_id)
    saved_pr = review_history_service.save_review(
        db=db,
        pr_data={
            "github_repo_id": 9001,
            "pull_number": 4,
            "title": "Add dashboard endpoint",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/dash",
            "head_sha": "aaa111",
        },
        report={
            "summary": "PR summary",
            "overall_risk": "critical",
            "static_findings": [
                {
                    "tool": "ruff",
                    "rule_id": "F401",
                    "severity": "LOW",
                    "message": "Unused import",
                    "file_path": "a.py",
                    "category": "code_quality",
                }
            ],
            "ai_findings": [
                {
                    "category": "security",
                    "severity": "critical",
                    "confidence": 0.95,
                    "title": "SQL Injection",
                    "description": "Unsafe string query",
                    "file_path": "a.py",
                    "recommendation": "Use bound parameters",
                }
            ],
            "test_execution_results": {"status": "passed", "duration_seconds": 0.5},
        },
        review_comments=[],
        repository=repo_orm,
    )

    # Seed one repository branch review with failed test execution
    review_history_service.save_repository_review(
        db=db,
        repository=repo_orm,
        branch="main",
        commit_sha="bbb222",
        report={
            "summary": "Repo review",
            "overall_risk": "low",
            "static_findings": [],
            "ai_findings": [],
            "test_execution_results": {"status": "failed", "duration_seconds": 0.8},
        },
    )

    # 2. Check GET /history/dashboard
    dash = client.get("/history/dashboard")
    assert dash.status_code == 200
    d = dash.json()
    assert d["total_repositories"] == 1
    assert d["total_pull_requests"] == 1
    assert d["total_reviews"] == 2
    assert d["total_findings"] == 2
    assert d["critical_high_findings"] == 1
    assert d["severity_distribution"]["critical"] == 1
    assert d["severity_distribution"]["low"] == 1
    assert d["passed_test_executions"] == 1
    assert d["failed_test_executions"] == 1
    assert len(d["recent_reviews"]) == 2

    # 3. Check GET /history/reviews filtering
    all_revs = client.get(f"/history/reviews?repository_id={repo_id}")
    assert all_revs.status_code == 200
    assert all_revs.json()["total"] == 2

    repo_only = client.get("/history/reviews?review_type=repository")
    assert repo_only.status_code == 200
    assert repo_only.json()["total"] == 1

    # 4. Check POST /github/pull-requests enrichment
    monkeypatch.setattr(
        github_services,
        "list_pull_requests",
        lambda owner, repo_name, state="open", limit=20: [
            {
                "github_repo_id": 9001,
                "number": 4,
                "title": "Add dashboard endpoint",
                "state": "open",
                "base_branch": "main",
                "head_branch": "feat/dash",
                "head_sha": "aaa111",
                "html_url": "https://github.com/alice/demo/pull/4",
            },
            {
                "github_repo_id": 9001,
                "number": 5,
                "title": "Unreviewed PR",
                "state": "open",
                "base_branch": "main",
                "head_branch": "feat/new",
                "head_sha": "ccc333",
                "html_url": "https://github.com/alice/demo/pull/5",
            },
        ],
    )

    pulls_resp = client.post(
        "/github/pull-requests",
        json={"owner": "alice", "repo_name": "demo", "state": "open"},
    )
    assert pulls_resp.status_code == 200
    pulls = pulls_resp.json()
    assert pulls[0]["reviewed"] is True
    assert pulls[0]["latest_review_id"] == saved_pr["review_id"]
    assert pulls[1]["reviewed"] is False
    assert pulls[1]["latest_review_id"] is None
