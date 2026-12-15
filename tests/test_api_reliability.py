import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.core.rate_limiter as rl_module
from app.api.dependencies import get_current_user
from app.api.routes import health as health_route
from app.config import settings
from app.core.reliability import (
    RequestContextAndTimeoutMiddleware,
    register_exception_handlers,
)
from app.main import app


def test_health_and_readiness_endpoints(monkeypatch):
    with TestClient(app) as client:
        # 1. Liveness /health
        h = client.get("/health", headers={"X-Request-ID": "req-health-123"})
        assert h.status_code == 200
        assert h.headers.get("x-request-id") == "req-health-123"
        hb = h.json()
        assert hb["status"] == "healthy"
        assert hb["version"] == "0.1.0"
        assert "timestamp" in hb

        # 2. Readiness /ready when DB & Redis pass
        monkeypatch.setattr(health_route, "check_database_connection", lambda: True)
        monkeypatch.setattr(health_route, "check_redis_connection", lambda: True)
        r_ok = client.get("/ready")
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "ready"
        assert r_ok.json()["checks"]["database"]["status"] == "ok"
        assert r_ok.json()["checks"]["redis"]["status"] == "ok"

        # 3. Readiness /ready when Redis fails -> 503
        monkeypatch.setattr(health_route, "check_redis_connection", lambda: False)
        r_no_redis = client.get("/ready")
        assert r_no_redis.status_code == 503
        assert r_no_redis.json()["status"] == "not_ready"
        assert r_no_redis.json()["checks"]["redis"]["status"] == "down"

        # 4. Readiness /ready when DB raises exception -> 503 without leaking credentials
        def _db_boom():
            raise RuntimeError("postgresql+psycopg://admin:secret@localhost:5432/db down")

        monkeypatch.setattr(health_route, "check_database_connection", _db_boom)
        monkeypatch.setattr(health_route, "check_redis_connection", lambda: True)
        r_no_db = client.get("/ready")
        assert r_no_db.status_code == 503
        assert r_no_db.json()["checks"]["database"]["status"] == "down"
        assert "secret" not in r_no_db.text

        # 5. Optional worker readiness check
        monkeypatch.setattr(health_route, "check_database_connection", lambda: True)
        monkeypatch.setattr(settings, "READINESS_CHECK_WORKERS", True)
        monkeypatch.setattr(
            health_route.celery_app.control,
            "inspect",
            lambda timeout=1.5: SimpleNamespace(ping=lambda: {"celery@w1": {"ok": "pong"}}),
        )
        r_workers = client.get("/ready")
        assert r_workers.status_code == 200
        assert r_workers.json()["checks"]["celery_workers"]["active_workers"] == 1


def test_rate_limiting_redis_and_memory_fallback_and_exemptions(monkeypatch):
    rl_module.rate_limiter.reset_memory()
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_AUTH_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "RATE_LIMIT_REVIEW_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "RATE_LIMIT_DEFAULT_PER_MINUTE", 3)

    # 1. Mock Redis pipeline to verify distributed rate-limiter path
    counters: dict[str, int] = {}

    class _FakePipe:
        def __init__(self):
            self._key = ""

        def incr(self, key: str, amount: int = 1):
            self._key = key
            counters[key] = counters.get(key, 0) + amount
            return self

        def expire(self, _key: str, _ttl: int):
            return self

        def execute(self):
            return [counters[self._key], True]

    class _FakeRedis:
        def pipeline(self):
            return _FakePipe()

        def close(self):
            pass

    monkeypatch.setattr(rl_module, "get_redis_client", lambda: _FakeRedis())

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=42,
        github_user_id=4200,
        username="dev",
        email="dev@example.com",
        avatar_url=None,
        role="developer",
        is_active=True,
        encrypted_github_token=None,
        last_login_at=None,
        created_at=datetime.now(UTC),
    )
    try:
        with TestClient(app) as client:
            # Auth endpoint allows 2/min then 429
            assert client.get("/auth/me").status_code == 200
            assert client.get("/auth/me").status_code == 200
            r3 = client.get("/auth/me")
            assert r3.status_code == 429
            assert r3.headers.get("retry-after") is not None
            assert r3.headers.get("x-ratelimit-limit") == "2"
            assert r3.headers.get("x-ratelimit-remaining") == "0"
            assert r3.json()["error"]["code"] == "rate_limit_exceeded"

            # /health remains exempt even when rate limits are exhausted
            for _ in range(5):
                assert client.get("/health").status_code == 200

            # 2. Memory fallback works when Redis is unavailable
            rl_module.rate_limiter.reset_memory()
            monkeypatch.setattr(
                rl_module,
                "get_redis_client",
                lambda: (_ for _ in ()).throw(rl_module.RedisError("redis offline")),
            )
            r_m1 = client.post(
                "/review/analyze",
                json={"code": "x = 1", "file_path": "a.py", "language": "python"},
            )
            r_m2 = client.post(
                "/review/analyze",
                json={"code": "x = 1", "file_path": "a.py", "language": "python"},
            )
            r_m3 = client.post(
                "/review/analyze",
                json={"code": "x = 1", "file_path": "a.py", "language": "python"},
            )
            assert r_m1.status_code == 200
            assert r_m2.status_code == 200
            assert r_m3.status_code == 429
    finally:
        app.dependency_overrides.clear()
        rl_module.rate_limiter.reset_memory()


def test_unified_error_envelope_and_api_v1_routing():
    rl_module.rate_limiter.reset_memory()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=7,
        github_user_id=700,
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
            # Versioned /api/v1 route works identically to root route
            v1_me = client.get("/api/v1/auth/me")
            assert v1_me.status_code == 200
            assert v1_me.json()["username"] == "alice"

            # Validation error (422) preserves detail list + structured error envelope + request_id
            bad_val = client.post(
                "/api/v1/review/analyze",
                json={"code": "x = 1", "file_path": "../escape.py", "language": "python"},
            )
            assert bad_val.status_code == 422
            body = bad_val.json()
            assert isinstance(body["detail"], list)
            assert body["error"]["code"] == "validation_error"
            assert body["error"]["status_code"] == 422
            assert body["error"]["request_id"] == bad_val.headers.get("x-request-id")

            # HTTPException (404) includes unified error envelope
            not_found = client.get("/api/v1/does-not-exist")
            assert not_found.status_code == 404
            nf_body = not_found.json()
            assert nf_body["detail"] == "Not Found"
            assert nf_body["error"]["code"] == "http_404"
    finally:
        app.dependency_overrides.clear()


def test_request_timeout_middleware_returns_504():
    mini = FastAPI()
    register_exception_handlers(mini)
    mini.add_middleware(RequestContextAndTimeoutMiddleware, timeout_seconds=0.05)

    @mini.get("/slow")
    async def slow_endpoint():
        await asyncio.sleep(0.25)
        return {"ok": True}

    with TestClient(mini) as client:
        resp = client.get("/slow")
    assert resp.status_code == 504
    body = resp.json()
    assert body["error"]["code"] == "request_timeout"
    assert body["error"]["status_code"] == 504
    assert resp.headers.get("x-request-id") is not None
