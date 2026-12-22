import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.celery_app import celery_app
from app.database.base import Base
from app.database.session import build_engine_kwargs, get_db
from app.main import app
from app.models import BackgroundJob, Finding, PullRequest, Repository, Review, User
from app.services import job_service as job_module
from app.services.auth_service import auth_service
from app.services.job_service import job_service
from app.services.review_history_service import review_history_service
from app.tasks import health_tasks, review_tasks


def test_build_engine_kwargs_for_postgres_and_sqlite():
    pg_kwargs = build_engine_kwargs("postgresql+psycopg://user:pw@localhost:5432/db")
    assert pg_kwargs["pool_pre_ping"] is True
    assert pg_kwargs["pool_size"] >= 1
    assert pg_kwargs["pool_recycle"] >= 60
    assert "statement_timeout=" in pg_kwargs["connect_args"]["options"]

    sqlite_kwargs = build_engine_kwargs("sqlite:///./test.db")
    assert sqlite_kwargs["connect_args"] == {"check_same_thread": False}
    assert "pool_size" not in sqlite_kwargs


def test_celery_queue_routing_and_resilience_config():
    routes = celery_app.conf.task_routes
    assert routes["codesentinel.tasks.repository_review"]["queue"] == "reviews"
    assert routes["codesentinel.tasks.pull_request_review"]["queue"] == "reviews"
    assert routes["codesentinel.tasks.run_sandbox_tests"]["queue"] == "sandbox"
    assert routes["codesentinel.tasks.ping"]["queue"] == "health"
    assert routes["codesentinel.tasks.reap_stuck_jobs"]["queue"] == "health"
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_cancel_long_running_tasks_on_connection_loss is True
    assert celery_app.conf.worker_max_tasks_per_child >= 1
    assert "reap-stuck-jobs-every-5m" in celery_app.conf.beat_schedule


def test_failed_review_persistence_rolls_back_cleanly(monkeypatch):
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = session_local()
    try:
        user = User(github_user_id=1, username="alice")
        db.add(user)
        db.flush()
        repo = Repository(
            user_id=user.id,
            github_repo_id=10,
            name="demo",
            full_name="alice/demo",
            html_url="https://github.com/alice/demo",
        )
        db.add(repo)
        db.commit()

        monkeypatch.setattr(
            review_history_service,
            "_persist_findings_and_tests",
            lambda **_kw: (_ for _ in ()).throw(RuntimeError("simulated persistence error")),
        )

        with pytest.raises(RuntimeError, match="simulated persistence error"):
            review_history_service.save_review(
                db=db,
                pr_data={
                    "github_repo_id": 10,
                    "pull_number": 5,
                    "title": "PR",
                    "state": "open",
                    "base_branch": "main",
                    "head_branch": "feat",
                    "head_sha": "abc1234",
                },
                report={"summary": "partial", "overall_risk": "low"},
                review_comments=[],
                repository=repo,
            )

        # Rollback ensures no orphan PullRequest, Review, or Finding rows remain
        assert db.query(PullRequest).count() == 0
        assert db.query(Review).count() == 0
        assert db.query(Finding).count() == 0
    finally:
        db.close()
        Base.metadata.drop_all(engine)


def test_task_idempotency_soft_time_limit_stuck_reaper_and_admin_endpoints(monkeypatch):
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

    dlq_store: list[str] = []

    class _FakeRedis:
        def pipeline(self):
            class _Pipe:
                def lpush(self, _k, val):
                    dlq_store.insert(0, val)
                    return self

                def ltrim(self, _k, start, stop):
                    del dlq_store[stop + 1 :]
                    return self

                def execute(self):
                    return [len(dlq_store), True]

            return _Pipe()

        def llen(self, _k):
            return len(dlq_store)

        def lrange(self, _k, start, stop):
            return dlq_store[start : stop + 1]

        def close(self):
            pass

    monkeypatch.setattr(job_module, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(review_tasks, "SessionLocal", session_local)
    monkeypatch.setattr(health_tasks, "SessionLocal", session_local)

    def _override_get_db():
        db = session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    db = session_local()

    try:
        admin = User(github_user_id=99, username="admin", role="admin", platform_role="super_admin", is_active=True)
        db.add(admin)
        db.commit()

        # 1. Idempotency: already-terminal job is NOT re-executed on redelivery
        job_service.create_job(
            db,
            task_id="done-task-1",
            task_type="repository_review",
            user_id=admin.id,
            payload={"owner": "admin", "repo_name": "demo"},
            dedup_key="repo:done-task-1",
        )
        job_service.mark_success(
            db,
            "done-task-1",
            result={"review_id": 123, "status": "completed"},
        )
        res = review_tasks._execute_repository_review_task(
            SimpleNamespace(request=SimpleNamespace(id="done-task-1", retries=0), max_retries=3),
            db=db,
            task_id="done-task-1",
            owner="admin",
            repo_name="demo",
            branch="main",
            user_id=admin.id,
            enable_multi_agent=False,
            started=0.0,
        )
        assert res["review_id"] == 123

        # 2. SoftTimeLimitExceeded marks job FAILURE without retrying & pushes to DLQ
        job_service.create_job(
            db,
            task_id="timeout-task-2",
            task_type="repository_review",
            user_id=admin.id,
            payload={"owner": "admin", "repo_name": "demo"},
            dedup_key="repo:timeout-task-2",
        )
        fake_task = SimpleNamespace(
            name="codesentinel.tasks.repository_review",
            request=SimpleNamespace(id="timeout-task-2", retries=0),
            max_retries=3,
        )
        with pytest.raises(SoftTimeLimitExceeded):
            review_tasks._handle_task_exception(
                fake_task,
                db,
                "timeout-task-2",
                "Running AI review",
                SoftTimeLimitExceeded(),
            )
        t_row = job_service.get_job_raw(db, "timeout-task-2")
        assert t_row is not None and t_row.status == "FAILURE"
        assert "soft time limit" in (t_row.error_message or "").lower()
        assert len(dlq_store) == 1

        # 3. Stuck-job reaper marks stale active job FAILURE & releases dedup_key
        stale_time = datetime.now(UTC) - timedelta(hours=2)
        stuck = BackgroundJob(
            task_id="stuck-task-3",
            task_type="pull_request_review",
            user_id=admin.id,
            dedup_key="pr:admin:demo:1",
            status="PROGRESS",
            current_stage="Running AI review",
            progress=55,
            payload={},
            started_at=stale_time,
            created_at=stale_time,
        )
        db.add(stuck)
        db.commit()

        admin_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(admin)}"}
        with TestClient(app) as client:
            health_resp = client.get("/admin/jobs/health", headers=admin_hdr)
            assert health_resp.status_code == 200
            assert health_resp.json()["stuck_jobs"] == 1

            reap_resp = client.post(
                "/admin/jobs/reap-stuck?max_age_seconds=60",
                headers=admin_hdr,
            )
            assert reap_resp.status_code == 200
            assert reap_resp.json()["reaped_count"] == 1
            assert reap_resp.json()["reaped_job_ids"] == ["stuck-task-3"]

        # Dedup key is now free for a fresh submission
        fresh, created = job_service.create_job(
            db,
            task_id="fresh-task-4",
            task_type="pull_request_review",
            user_id=admin.id,
            payload={},
            dedup_key="pr:admin:demo:1",
        )
        assert created is True
        assert fresh.task_id == "fresh-task-4"
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_backup_restore_and_migration_scripts_syntax():
    for script_name in ("backup_db.sh", "restore_db.sh", "migrate_safe.sh", "reset_db.sh"):
        script_path = Path("scripts") / script_name
        assert script_path.is_file()
        proc = subprocess.run(
            ["bash", "-n", str(script_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{script_name} syntax check failed: {proc.stderr}"


def test_reset_db_script_help_and_production_guard():
    import os

    help_proc = subprocess.run(
        ["bash", "scripts/reset_db.sh", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0
    assert "--data-only" in help_proc.stdout
    assert "--yes" in help_proc.stdout

    env = os.environ.copy()
    env["APP_ENV"] = "production"
    env.pop("ALLOW_PROD_DB_RESET", None)
    prod_proc = subprocess.run(
        ["bash", "scripts/reset_db.sh", "--yes"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert prod_proc.returncode != 0
    assert "REFUSED" in prod_proc.stderr


def test_python_reset_db_script_modes_and_prod_guard(tmp_path, monkeypatch):
    import sys

    from scripts import reset_db

    db_file = tmp_path / "reset_test.db"
    db_url = f"sqlite:///{db_file}"

    # Create sample table & row in SQLite
    eng = create_engine(db_url)
    Base.metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(
            User.__table__.insert().values(github_user_id=777, username="alice", role="developer", is_active=True, created_at=datetime.now(UTC))
        )
    eng.dispose()

    # 1. Refuses when APP_ENV=production unless allow_production=True
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(PermissionError):
        reset_db.reset_and_upgrade_database(database_url=db_url, data_only=True)

    # 2. Data-only mode truncates rows and calls alembic.command.upgrade(..., "head")
    monkeypatch.setenv("APP_ENV", "development")
    upgraded: list[str] = []
    monkeypatch.setattr(reset_db.command, "upgrade", lambda _cfg, rev: upgraded.append(rev))

    res_data = reset_db.reset_and_upgrade_database(database_url=db_url, data_only=True)
    assert res_data["mode"] == "data_only"
    assert res_data["alembic_head"] == "8b4d6f1a2c50"
    assert upgraded == ["head"]

    eng_check = create_engine(db_url)
    with eng_check.connect() as conn:
        assert conn.execute(User.__table__.select()).fetchall() == []
    eng_check.dispose()

    # 3. Full reset removes SQLite DB file and calls alembic upgrade head
    assert db_file.exists()
    res_full = reset_db.reset_and_upgrade_database(database_url=db_url, data_only=False)
    assert res_full["mode"] == "full_reset"
    assert not db_file.exists()
    assert upgraded == ["head", "head"]

    # 4. CLI --help exits cleanly
    proc = subprocess.run(
        [sys.executable, "scripts/reset_db.py", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--data-only" in proc.stdout
