import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database.base import Base
from app.models import (
    AuthSession,
    BackgroundJob,
    CodeChunk,
    PullRequest,
    Repository,
    Review,
    User,
)
from scripts.audit_multitenant_readiness import main, run_readiness_audit


def _init_sqlite_file_db(db_path):
    db_url = f"sqlite:///{db_path}"
    engine = create_engine(db_url)

    @event.listens_for(engine, "connect")
    def _enable_fks(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return db_url, engine


def test_audit_reports_ready_on_clean_database(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_USERNAMES", "")
    db_url, engine = _init_sqlite_file_db(tmp_path / "clean.db")
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        with session_local() as db:
            alice = User(
                github_user_id=101,
                username="alice",
                role="developer",
                encrypted_github_token="super-secret-encrypted-blob",
            )
            db.add(alice)
            db.flush()

            repo = Repository(
                user_id=alice.id,
                github_repo_id=5001,
                name="demo",
                full_name="alice/demo",
                html_url="https://github.com/alice/demo",
            )
            db.add(repo)
            db.flush()

            pr = PullRequest(
                repository_id=repo.id,
                number=1,
                title="PR 1",
                state="open",
                base_branch="main",
                head_branch="feat",
                head_sha="abc123",
                html_url="https://github.com/alice/demo/pull/1",
            )
            db.add(pr)
            db.flush()

            review = Review(
                pull_request_id=pr.id,
                repository_id=repo.id,
                review_type="pull_request",
                branch="feat",
                head_sha="abc123",
                status="completed",
                overall_risk="low",
            )
            db.add(review)
            db.add(
                CodeChunk(
                    repository_id=repo.id,
                    repository_name="alice/demo",
                    branch="main",
                    commit_sha="abc123",
                    file_path="app.py",
                    language="Python",
                    start_line=1,
                    end_line=5,
                    content_hash="h1",
                    content="x = 1",
                    embedding=[0.1, 0.2],
                    embedding_model="local-hash-128",
                )
            )
            db.add(
                BackgroundJob(
                    task_id="job-1",
                    task_type="repository_review",
                    user_id=alice.id,
                    repository_id=repo.id,
                    status="SUCCESS",
                    payload={"owner": "alice", "repo_name": "demo"},
                )
            )
            db.add(
                AuthSession(
                    user_id=alice.id,
                    token_jti="jti-1",
                    refresh_token_hash="hash-1",
                    expires_at=datetime.now(UTC) + timedelta(days=1),
                )
            )
            db.commit()

        report = run_readiness_audit(database_url=db_url)
        assert report["readiness_status"] == "ready"
        assert report["blockers"] == []
        assert report["warnings"] == []
        assert report["alembic"]["single_head"] is True
        assert report["summary"]["users"]["total"] == 1
        assert report["summary"]["repositories"]["duplicate_github_repo_id_count"] == 0
        assert report["summary"]["reviews_and_prs"]["reviews_unresolvable_count"] == 0
        assert report["summary"]["code_chunks"]["missing_repository_id"] == 0
        assert "super-secret-encrypted-blob" not in json.dumps(report)
    finally:
        engine.dispose()


def test_audit_detects_duplicate_github_repo_ids_and_orphaned_records(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_USERNAMES", "alice")
    db_url, engine = _init_sqlite_file_db(tmp_path / "conflicts.db")
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        with session_local() as db:
            alice = User(github_user_id=101, username="alice", role="admin")
            bob = User(github_user_id=202, username="bob", role="developer")
            db.add_all([alice, bob])
            db.flush()

            # Both Alice and Bob registered the same GitHub repository ID
            db.add_all([
                Repository(
                    user_id=alice.id,
                    github_repo_id=9999,
                    name="shared",
                    full_name="org/shared",
                    html_url="https://github.com/org/shared",
                ),
                Repository(
                    user_id=bob.id,
                    github_repo_id=9999,
                    name="shared",
                    full_name="org/shared",
                    html_url="https://github.com/org/shared",
                ),
            ])
            db.flush()

            # Unresolvable review (no PR and no repository_id)
            db.add(
                Review(
                    pull_request_id=None,
                    repository_id=None,
                    review_type="repository",
                    branch="main",
                    head_sha="deadbeef",
                    status="completed",
                    overall_risk="low",
                )
            )
            # Local orphan code chunk + active background job without repository_id
            db.add(
                CodeChunk(
                    repository_id=None,
                    repository_name="local/repository",
                    branch="main",
                    commit_sha="HEAD",
                    file_path="a.py",
                    language="Python",
                    start_line=1,
                    end_line=2,
                    content_hash="h2",
                    content="y = 2",
                    embedding=[0.2, 0.3],
                    embedding_model="local-hash-128",
                )
            )
            db.add(
                BackgroundJob(
                    task_id="job-active",
                    task_type="repository_review",
                    user_id=bob.id,
                    repository_id=None,
                    status="PENDING",
                    payload={"owner": "org", "repo_name": "shared"},
                )
            )
            db.commit()

        exit_code = main(["--database-url", db_url, "--json"])
        captured = capsys.readouterr()
        payload = json.loads(captured.out)

        assert exit_code == 2
        assert payload["readiness_status"] == "blocked"
        assert payload["summary"]["repositories"]["duplicate_github_repo_id_count"] == 1
        assert payload["summary"]["reviews_and_prs"]["reviews_unresolvable_count"] == 1
        assert payload["summary"]["code_chunks"]["local_repository_chunks"] == 1
        assert payload["summary"]["background_jobs"]["active"] == 1
        assert len(payload["warnings"]) >= 3

        # --warn-only returns exit code 0 even when blockers exist
        assert main(["--database-url", db_url, "--warn-only"]) == 0
    finally:
        engine.dispose()


def test_audit_reports_missing_tables(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'empty.db'}"
    engine = create_engine(db_url)
    engine.dispose()

    report = run_readiness_audit(database_url=db_url)
    assert report["readiness_status"] == "blocked"
    assert "users" in report["missing_tables"]
