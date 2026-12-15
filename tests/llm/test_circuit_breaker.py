from __future__ import annotations

from redis.exceptions import RedisError

from app.config import settings
from app.services.llm.circuit_breaker import LLMCircuitBreaker


def test_circuit_breaker_opens_resets_and_disables_credentials(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_THRESHOLD", 2)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_RESET_SECONDS", 30)

    now = {"t": 1000.0}
    cb = LLMCircuitBreaker(clock_fn=lambda: now["t"])

    assert cb.is_available("groq", "openai/gpt-oss-20b") == (True, None)

    opened1 = cb.record_failure("groq", "openai/gpt-oss-20b", reason="timeout")
    assert opened1 is False
    assert cb.is_available("groq", "openai/gpt-oss-20b") == (True, None)

    opened2 = cb.record_failure("groq", "openai/gpt-oss-20b", reason="timeout")
    assert opened2 is True
    ok, reason = cb.is_available("groq", "openai/gpt-oss-20b")
    assert ok is False
    assert reason == "timeout"

    # After reset window expires, circuit allows probe and closes on success
    now["t"] += 31.0
    assert cb.is_available("groq", "openai/gpt-oss-20b") == (True, None)
    cb.record_success("groq", "openai/gpt-oss-20b")
    assert cb.is_available("groq", "openai/gpt-oss-20b") == (True, None)

    # Credential disablement blocks provider regardless of model
    cb.disable_credentials("groq", "fp-bad", duration_seconds=60.0, reason="auth_error")
    ok_cred, cred_reason = cb.is_available("groq", "openai/gpt-oss-120b", credential_fp="fp-bad")
    assert ok_cred is False
    assert cred_reason == "auth_error"


def test_circuit_breaker_falls_back_safely_when_redis_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "redis")
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_THRESHOLD", 1)

    cb = LLMCircuitBreaker(
        redis_client_factory=lambda: (_ for _ in ()).throw(RedisError("Redis down")),
        clock_fn=lambda: 500.0,
    )
    opened = cb.record_failure("gemini", "gemini-2.5-flash", trip_immediately=True, reason="not_found")
    assert opened is True
    ok, reason = cb.is_available("gemini", "gemini-2.5-flash")
    assert ok is False
    assert reason == "not_found"
