import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import Repository, User
from app.services import embedding_service as emb_module
from app.services import review_memory_service as mem_module
from app.services.embedding_service import EmbeddingService
from app.services.auth_service import auth_service
from app.services.github_service import github_services
from app.services.review_memory_service import review_memory_service


@pytest.fixture
def client_and_db(monkeypatch):
    emb = EmbeddingService()
    monkeypatch.setattr(
        emb, "resolve_provider_and_model", lambda: ("local", "local-hash-128")
    )
    monkeypatch.setattr(emb_module, "embedding_service", emb)
    monkeypatch.setattr(mem_module, "embedding_service", emb)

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
        "get_authenticated_user",
        lambda: {"github_user_id": 101, "username": "alice"},
    )

    db = session_local()
    try:
        alice = User(github_user_id=101, username="alice")
        bob = User(github_user_id=202, username="bob")
        db.add_all([alice, bob])
        db.flush()

        repo_alice = Repository(
            user_id=alice.id,
            github_repo_id=1001,
            name="demo",
            full_name="alice/demo",
            html_url="https://github.com/alice/demo",
        )
        repo_bob = Repository(
            user_id=bob.id,
            github_repo_id=2002,
            name="secret",
            full_name="bob/secret",
            html_url="https://github.com/bob/secret",
        )
        db.add_all([repo_alice, repo_bob])
        db.commit()
        db.refresh(repo_alice)
        db.refresh(repo_bob)

        token = auth_service.create_access_token(alice)
        with TestClient(app) as client:
            client.headers.update({"Authorization": f"Bearer {token}"})
            yield client, db, repo_alice, repo_bob
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_review_memory_persistence_recurring_addressed_and_revalidation(client_and_db):
    _client, db, repo_alice, repo_bob = client_and_db

    finding_sec = {
        "file_path": "app/dao.py",
        "category": "security",
        "severity": "high",
        "title": "SQL injection in get_user",
        "description": "Unsanitized user input in query.",
        "evidence": "cursor.execute(f'SELECT * FROM users WHERE name={username}')",
        "recommendation": "Use parameterized queries.",
        "line": 12,
    }
    finding_bug = {
        "file_path": "app/utils.py",
        "category": "bug",
        "severity": "medium",
        "title": "Unchecked None return value",
        "description": "Missing None guard.",
        "evidence": "return user.email.lower()",
        "recommendation": "Check if user is None.",
        "line": 7,
    }

    # Review 1 records both findings as open.
    saved1 = review_memory_service.record_review_findings(
        db=db,
        repository_id=repo_alice.id,
        review_id=None,
        commit_sha="sha-1",
        findings=[finding_sec, finding_bug],
        reviewed_files={"app/dao.py", "app/utils.py"},
    )
    assert len(saved1) == 2
    assert all(m.status == "open" and m.occurrence_count == 1 for m in saved1)

    # Review 2: SQLi recurs, while utils.py bug was fixed and absent in new review of utils.py!
    review_memory_service.record_review_findings(
        db=db,
        repository_id=repo_alice.id,
        review_id=None,
        commit_sha="sha-2",
        findings=[finding_sec],
        reviewed_files={"app/dao.py", "app/utils.py"},
    )

    # Retrieve & revalidate against commit 3 where dao.py is STILL vulnerable, utils.py is clean.
    db.expire_all()
    db.rollback()
    summary = review_memory_service.retrieve_and_revalidate(
        db=db,
        repository_id=repo_alice.id,
        current_files=[
            {
                "file_path": "app/dao.py",
                "content": "def get_user(cursor, username):\n    cursor.execute(f'SELECT * FROM users WHERE name={username}')\n",
            },
            {
                "file_path": "app/utils.py",
                "content": "def email(user):\n    return user.email.lower() if user else ''\n",
            },
        ],
        current_findings=[finding_sec],
        focus_files=["app/dao.py", "app/utils.py"],
        query="sql injection user",
    )

    assert len(summary.recurring_issues) == 1
    assert summary.recurring_issues[0].occurrence_count == 2
    assert len(summary.repeated_vulnerabilities) == 1
    assert len(summary.addressed_memories) == 1
    assert summary.addressed_memories[0].file_path == "app/utils.py"

    # Revalidation separates still-present vs resolved issues.
    reval_by_file = {item.memory.file_path: item.revalidation_status for item in summary.relevant_memories}
    assert reval_by_file["app/dao.py"] == "reproduced_in_current_commit"
    assert reval_by_file["app/utils.py"] == "not_reproduced_in_current_commit"

    # Repo isolation: bob/secret sees nothing from alice/demo.
    bob_summary = review_memory_service.retrieve_and_revalidate(
        db=db,
        repository_id=repo_bob.id,
        current_files=[],
    )
    assert bob_summary.relevant_memories == []


def test_dismissed_suppression_and_memory_api_controls(client_and_db):
    client, db, repo_alice, repo_bob = client_and_db

    finding_style = {
        "file_path": "app/service.py",
        "category": "quality",
        "severity": "low",
        "title": "Prefer helper extraction",
        "description": "Long function body.",
        "recommendation": "Extract helper function.",
        "line": 20,
    }
    finding_bug = {
        "file_path": "app/service.py",
        "category": "bug",
        "severity": "high",
        "title": "Division by zero risk",
        "description": "Denominator may be zero.",
        "recommendation": "Guard denominator > 0.",
        "line": 30,
    }
    saved = review_memory_service.record_review_findings(
        db=db,
        repository_id=repo_alice.id,
        review_id=None,
        commit_sha="sha-a",
        findings=[finding_style, finding_bug],
    )
    style_id = next(m.id for m in saved if m.category == "quality")
    bug_id = next(m.id for m in saved if m.category == "bug")

    # 1. List memories via HTTP
    resp = client.get(f"/memory/{repo_alice.id}")
    assert resp.status_code == 200
    assert resp.json()["total"] == 2
    assert resp.json()["memory_enabled"] is True

    # 2. Ownership check blocks accessing Bob's repo memory
    assert client.get(f"/memory/{repo_bob.id}").status_code == 404

    # 3. Dismiss one finding and verify future finding suppression does not re-report it
    patch_resp = client.patch(
        f"/memory/{repo_alice.id}/items/{style_id}",
        json={"status": "dismissed", "resolution_note": "Intentional helper layout"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["status"] == "dismissed"

    db.expire_all()
    db.rollback()
    summary = review_memory_service.retrieve_and_revalidate(
        db=db,
        repository_id=repo_alice.id,
        current_files=[{"file_path": "app/service.py", "content": ""}],
        current_findings=[finding_style, finding_bug],
    )
    filtered = review_memory_service.apply_memory_to_findings(
        [finding_style, finding_bug], summary
    )
    assert len(filtered) == 1
    assert filtered[0]["title"] == "Division by zero risk"
    assert filtered[0]["is_recurring"] is True

    # 4. Delete individual memory record
    del_item = client.delete(f"/memory/{repo_alice.id}/items/{bug_id}")
    assert del_item.status_code == 200
    assert client.get(f"/memory/{repo_alice.id}").json()["total"] == 1

    # 5. Disable review memory for repository -> blocks recording & retrieval
    toggle = client.patch(
        f"/memory/{repo_alice.id}/settings",
        json={"memory_enabled": False},
    )
    assert toggle.status_code == 200
    assert toggle.json()["memory_enabled"] is False
    db.expire_all()
    db.rollback()

    no_op = review_memory_service.record_review_findings(
        db=db,
        repository_id=repo_alice.id,
        review_id=None,
        commit_sha="sha-b",
        findings=[finding_bug],
    )
    assert no_op == []
    disabled_summary = review_memory_service.retrieve_and_revalidate(
        db=db,
        repository_id=repo_alice.id,
        current_files=[],
    )
    assert disabled_summary.memory_enabled is False
    assert disabled_summary.relevant_memories == []

    # 6. Clear repository memory
    clear_resp = client.delete(f"/memory/{repo_alice.id}")
    assert clear_resp.status_code == 200
    assert clear_resp.json()["deleted_count"] == 1
    assert client.get(f"/memory/{repo_alice.id}").json()["total"] == 0
