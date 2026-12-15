import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import jobs as jobs_route
from app.celery_app import celery_app
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.services import test_runner
from app.services.github_service import github_services
from app.services.test_runner import PythonDockerTestRunner
from app.tasks import review_tasks


def test_sandbox_runner_uses_configured_sandbox_work_dir_and_security_flags(
    tmp_path,
    monkeypatch,
):
    sandbox_dir = tmp_path / "shared-sandbox"
    monkeypatch.setattr(test_runner.settings, "SANDBOX_WORK_DIR", str(sandbox_dir))

    captured = {}
    real_run = subprocess.run

    def fake_run(command, capture_output, text, timeout, check):
        captured["command"] = command
        mount_arg = command[command.index("--mount") + 1]
        src_part = next(p for p in mount_arg.split(",") if p.startswith("src="))
        workspace = Path(src_part.split("=", 1)[1])
        captured["workspace"] = workspace

        env = os.environ.copy()
        env["PYTHONPATH"] = str(workspace)
        return real_run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
            cwd=workspace,
            env=env,
            capture_output=capture_output,
            text=text,
            timeout=timeout,
            check=check,
        )

    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)

    runner = PythonDockerTestRunner()
    result = runner.run_tests(
        files=[{"file_path": "calc.py", "language": "Python", "content": "def add(a, b): return a + b\n"}],
        generated_tests=[
            {
                "file_path": "calc.py",
                "framework": "pytest",
                "test_code": "def test_add():\n    assert add(1, 2) == 3\n",
            }
        ],
    )

    assert result["status"] == "passed"
    assert captured["workspace"].parent == sandbox_dir
    cmd = captured["command"]
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert "--read-only" in cmd
    assert "--cap-drop" in cmd and cmd[cmd.index("--cap-drop") + 1] == "ALL"
    assert "--security-opt" in cmd and cmd[cmd.index("--security-opt") + 1] == "no-new-privileges"
    assert "--user" in cmd and cmd[cmd.index("--user") + 1] == "10001:10001"


def test_docker_compose_config_includes_postgres_redis_worker_and_proxy():
    compose = yaml.safe_load(Path("docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    assert {"postgres", "redis", "docker-proxy", "celery-worker"}.issubset(services.keys())

    worker = services["celery-worker"]
    assert worker["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert worker["depends_on"]["redis"]["condition"] == "service_healthy"
    assert worker["environment"]["DOCKER_HOST"] == "tcp://docker-proxy:2375"
    # Worker itself must not mount raw docker.sock directly.
    assert all("/var/run/docker.sock" not in str(v) for v in worker.get("volumes", []))

    proxy = services["docker-proxy"]
    assert proxy["environment"]["EXEC"] == 0
    assert proxy["environment"]["SECRETS"] == 0
    assert compose["networks"]["codesentinel-sandbox-net"]["internal"] is True


def test_end_to_end_async_pr_job_flow_from_submission_to_result(monkeypatch):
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
    monkeypatch.setattr(review_tasks, "SessionLocal", session_local)

    prev_always_eager = celery_app.conf.get("task_always_eager", False)
    prev_eager_propagates = celery_app.conf.get("task_eager_propagates", False)
    prev_broker = celery_app.conf.get("broker_url")
    prev_backend = celery_app.conf.get("result_backend")
    prev_cached_backend = celery_app.__dict__.pop("backend", None)
    celery_app.conf.update(
        task_always_eager=True,
        task_eager_propagates=True,
        broker_url="memory://",
        result_backend="cache+memory://",
    )

    monkeypatch.setattr(
        github_services,
        "get_user_by_token",
        lambda _token: {"github_user_id": 101, "username": "octocat"},
    )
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
    monkeypatch.setattr(
        review_tasks,
        "fetch_pull_request",
        lambda owner, repo_name, pull_number: {
            "github_repo_id": 9001,
            "owner": owner,
            "repo_name": repo_name,
            "pull_number": pull_number,
            "title": "Async PR",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/async",
            "base_sha": "0000",
            "head_sha": "fedcba123",
            "html_url": f"https://github.com/{owner}/{repo_name}/pull/{pull_number}",
            "changed_files": [],
        },
    )
    monkeypatch.setattr(
        review_tasks.analysis_service,
        "analyze_pull_request",
        lambda pr_data, on_progress=None: {
            "message": "PR analysis completed.",
            "review_comments": [
                {
                    "file_path": "app.py",
                    "line": 4,
                    "severity": "medium",
                    "body": "Add docstring.",
                }
            ],
            "report": {
                "summary": "Async review summary",
                "overall_risk": "low",
                "static_findings": [],
                "ai_findings": [],
                "test_execution_results": {"status": "passed", "duration_seconds": 0.2},
            },
        },
    )
    monkeypatch.setattr(
        jobs_route,
        "AsyncResult",
        lambda task_id, app=None: SimpleNamespace(state="SUCCESS", info=None),
    )

    try:
        with TestClient(app) as client:
            client.headers.update({"Authorization": "Bearer ghp_test_octocat_token"})
            submit_resp = client.post(
                "/jobs/pull-request-review",
                json={"owner": "octocat", "repo_name": "demo", "pull_number": 15},
            )
            assert submit_resp.status_code == 202
            job_id = submit_resp.json()["job_id"]

            status_resp = client.get(f"/jobs/{job_id}")
            assert status_resp.status_code == 200
            status_body = status_resp.json()
            assert status_body["status"] == "SUCCESS"
            assert status_body["progress"] == 100
            review_id = status_body["review_id"]
            assert isinstance(review_id, int)

            result_resp = client.get(f"/jobs/{job_id}/result")
            assert result_resp.status_code == 200
            result_body = result_resp.json()
            assert result_body["status"] == "SUCCESS"
            assert result_body["review"]["id"] == review_id
            assert result_body["review"]["status"] == "completed"
            assert result_body["review"]["summary"] == "Async review summary"
            assert len(result_body["review"]["review_comments"]) == 1
            assert result_body["review"]["review_comments"][0]["status"] == "draft"
    finally:
        app.dependency_overrides.clear()
        celery_app.conf.update(
            task_always_eager=prev_always_eager,
            task_eager_propagates=prev_eager_propagates,
            broker_url=prev_broker,
            result_backend=prev_backend,
        )
        celery_app.__dict__.pop("backend", None)
        if prev_cached_backend is not None:
            celery_app.__dict__["backend"] = prev_cached_backend
        Base.metadata.drop_all(engine)
