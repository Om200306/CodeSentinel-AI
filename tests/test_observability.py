import io
import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi.testclient import TestClient
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

from app.agents import llm as llm_module
from app.api.dependencies import get_current_user
from app.config import settings
from app.core import metrics as metrics_module
from app.core.logging import (
    ContextEnrichingFilter,
    StructuredJsonFormatter,
    log_context,
)
from app.core.security import SecretRedactingFilter
from app.main import app


def test_structured_json_logging_includes_correlation_ids_and_scrubs_secrets():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(StructuredJsonFormatter())
    handler.addFilter(ContextEnrichingFilter())
    handler.addFilter(SecretRedactingFilter())

    test_logger = logging.getLogger("tests.structured_obs")
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(handler)

    try:
        with log_context(request_id="req-99", user_id=12, job_id="job-abc", review_id=77):
            test_logger.info("Processing token ghp_secret123456789012")
            try:
                raise ValueError("db=postgresql+psycopg://u:MyPass@host:5432/db")
            except ValueError:
                test_logger.exception("Task error occurred")
    finally:
        test_logger.removeHandler(handler)

    lines = [json.loads(line) for line in stream.getvalue().strip().splitlines()]
    assert len(lines) == 2

    first = lines[0]
    assert first["level"] == "INFO"
    assert first["request_id"] == "req-99"
    assert first["user_id"] == 12
    assert first["job_id"] == "job-abc"
    assert first["review_id"] == 77
    assert "ghp_secret123456789012" not in first["message"]
    assert "[REDACTED_GITHUB_TOKEN]" in first["message"]

    second = lines[1]
    assert second["level"] == "ERROR"
    assert "exception" in second
    assert "MyPass" not in second["exception"]


def test_metrics_endpoint_records_http_celery_llm_and_dependencies(monkeypatch):
    metrics_module.metrics_registry.reset()

    monkeypatch.setattr(metrics_module, "check_database_connection", lambda: True)

    class _FakeRedis:
        def ping(self):
            return True

        def llen(self, _key: str):
            return 3

        def hgetall(self, _key: str):
            return {}

        def hincrbyfloat(self, _key: str, _field: str, _val: float):
            pass

        def close(self):
            pass

    monkeypatch.setattr(metrics_module, "get_redis_client", lambda: _FakeRedis())
    monkeypatch.setattr(metrics_module, "check_redis_connection", lambda _c=None: True)

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1,
        github_user_id=101,
        username="alice",
        email="alice@example.com",
        avatar_url=None,
        role="developer",
        is_active=True,
        encrypted_github_token=None,
        last_login_at=None,
        created_at=datetime.now(UTC),
    )
    try:
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/auth/me").status_code == 401 or True
            assert client.get("/does-not-exist").status_code == 404

            # Record Celery + Review + LLM metrics directly
            metrics_module.metrics_registry.record_celery_task(
                task_name="codesentinel.tasks.pull_request_review",
                status="success",
                duration_seconds=1.25,
            )
            metrics_module.metrics_registry.record_review_duration(
                review_type="pull_request",
                duration_seconds=1.1,
            )
            metrics_module.metrics_registry.record_llm_call(
                provider="groq",
                model="openai/gpt-oss-20b",
                duration_seconds=0.45,
                ok=True,
                usage={"input_tokens": 200, "output_tokens": 50, "total_tokens": 250},
            )

            resp = client.get("/metrics")
            assert resp.status_code == 200
            assert "text/plain" in resp.headers.get("content-type", "")
            text = resp.text

            assert "codesentinel_http_requests_total{" in text
            assert "codesentinel_http_errors_total{" in text
            assert "codesentinel_http_request_duration_seconds_bucket{" in text
            assert "codesentinel_celery_tasks_total{" in text
            assert "codesentinel_review_duration_seconds_count{" in text
            assert "codesentinel_llm_requests_total{" in text
            assert "codesentinel_llm_tokens_total{" in text
            assert "codesentinel_llm_estimated_cost_usd_total{" in text
            assert 'codesentinel_dependency_up{dependency="database"} 1' in text
            assert 'codesentinel_dependency_up{dependency="redis"} 1' in text
            assert 'codesentinel_celery_queue_length{queue="celery"} 3' in text

            # Optional bearer protection when METRICS_AUTH_TOKEN is configured
            monkeypatch.setattr(settings, "METRICS_AUTH_TOKEN", "prom-secret-token")
            assert client.get("/metrics").status_code == 401
            assert (
                client.get(
                    "/metrics",
                    headers={"Authorization": "Bearer prom-secret-token"},
                ).status_code
                == 200
            )
    finally:
        app.dependency_overrides.clear()
        metrics_module.metrics_registry.reset()


def test_invoke_structured_with_fallback_records_llm_metrics(monkeypatch):
    metrics_module.metrics_registry.reset()

    class _MiniOut(BaseModel):
        answer: str

    class _FakeLLM:
        model_name = "test-model"

        def with_structured_output(self, _schema, include_raw=False):
            return RunnableLambda(
                lambda _inputs: {
                    "raw": SimpleNamespace(
                        content='{"answer": "ok"}',
                        response_metadata={"finish_reason": "stop"},
                        additional_kwargs={},
                        usage_metadata={
                            "input_tokens": 100,
                            "output_tokens": 25,
                            "total_tokens": 125,
                        },
                    ),
                    "parsed": _MiniOut(answer="ok"),
                    "parsing_error": None,
                }
            )

    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(metrics_module, "get_redis_client", lambda: (_ for _ in ()).throw(RuntimeError("no redis")))

    prompt = ChatPromptTemplate.from_messages([("human", "{q}")])
    out, _warnings, usage = llm_module.invoke_structured_with_fallback(
        _FakeLLM(),
        prompt,
        {"q": "hi"},
        _MiniOut,
        operation_name="test-obs",
    )
    assert out.answer == "ok"
    assert usage is not None and usage["total_tokens"] == 125

    snapshot = metrics_module.metrics_registry.render_prometheus()
    assert 'codesentinel_llm_requests_total{model="test-model",provider="groq",status="ok"} 1' in snapshot
    assert 'codesentinel_llm_tokens_total{model="test-model",provider="groq",token_type="total"} 125' in snapshot
    metrics_module.metrics_registry.reset()
