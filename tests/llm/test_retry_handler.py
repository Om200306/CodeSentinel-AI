from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.llm.exceptions import (
    LLMErrorCategory,
    classify_llm_error,
)
from app.services.llm.retry_handler import RetryHandler


class _StatusError(Exception):
    def __init__(self, message: str, *, status_code: int, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.response = SimpleNamespace(status_code=status_code, headers=headers or {})


def test_error_classification_matrix():
    c400 = classify_llm_error(_StatusError("bad input", status_code=400), provider="groq", model="m")
    assert c400.category == LLMErrorCategory.BAD_REQUEST
    assert c400.retryable is False
    assert c400.fallback_eligible is False

    c401 = classify_llm_error(_StatusError("invalid api key", status_code=401), provider="groq", model="m")
    assert c401.category == LLMErrorCategory.AUTH_ERROR
    assert c401.retryable is False
    assert c401.disable_credentials is True
    assert c401.fallback_eligible is True

    c404 = classify_llm_error(_StatusError("model_not_found", status_code=404), provider="groq", model="m")
    assert c404.category == LLMErrorCategory.NOT_FOUND
    assert c404.retryable is False
    assert c404.trip_circuit is True

    c429_tpm = classify_llm_error(
        _StatusError("Rate limit exceeded. Please try again in 4.5s", status_code=429),
        provider="groq",
        model="m",
    )
    assert c429_tpm.category == LLMErrorCategory.RATE_LIMIT
    assert c429_tpm.retryable is True
    assert c429_tpm.retry_after_seconds == pytest.approx(4.5)

    c429_daily = classify_llm_error(
        _StatusError("Tokens per day limit reached (TPD)", status_code=429),
        provider="groq",
        model="m",
    )
    assert c429_daily.category == LLMErrorCategory.DAILY_QUOTA_EXHAUSTED
    assert c429_daily.retryable is False
    assert c429_daily.trip_circuit is True

    c503 = classify_llm_error(_StatusError("service unavailable", status_code=503), provider="groq", model="m")
    assert c503.category == LLMErrorCategory.UNAVAILABLE
    assert c503.retryable is True

    c_timeout = classify_llm_error(TimeoutError("Request timed out"), provider="groq", model="m")
    assert c_timeout.category == LLMErrorCategory.TIMEOUT
    assert c_timeout.retryable is True


def test_retry_handler_exponential_backoff_jitter_and_retry_after():
    sleeps: list[float] = []
    now = {"t": 100.0}

    def _sleep(sec: float) -> None:
        sleeps.append(sec)
        now["t"] += sec

    # Deterministic jitter midpoint
    handler = RetryHandler(
        clock_fn=lambda: now["t"],
        sleep_fn=_sleep,
        jitter_fn=lambda lo, hi: (lo + hi) / 2.0,
    )

    attempts = {"count": 0}

    def _flaky():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _StatusError("429", status_code=429, headers={"Retry-After": "3.0"})
        if attempts["count"] == 2:
            raise _StatusError("500 internal error", status_code=500)
        return "ok"

    res, outcome = handler.execute(
        _flaky,
        provider="groq",
        model="openai/gpt-oss-20b",
        operation_name="test-retry",
        max_retries=3,
        base_delay=2.0,
        max_delay=10.0,
    )
    assert res == "ok"
    assert outcome.attempts == 3
    assert len(sleeps) == 2
    assert 3.0 <= sleeps[0] <= 3.5  # Retry-After + small jitter
    assert 2.0 <= sleeps[1] <= 4.0  # 2 * 2^1 with equal jitter [2.0, 4.0]


def test_retry_handler_enforces_deadline_and_escalates_large_retry_after():
    sleeps: list[float] = []
    handler = RetryHandler(
        clock_fn=lambda: 100.0,
        sleep_fn=sleeps.append,
        jitter_fn=lambda lo, hi: lo,
    )

    # Retry-After > max_delay escalates immediately for fallback without sleeping
    with pytest.raises(_StatusError):
        handler.execute(
            lambda: (_ for _ in ()).throw(
                _StatusError("429", status_code=429, headers={"Retry-After": "90"})
            ),
            provider="groq",
            model="m",
            operation_name="large-retry-after",
            max_retries=3,
            base_delay=1.0,
            max_delay=10.0,
        )
    assert sleeps == []

    # Overall deadline prevents waiting past budget
    with pytest.raises(_StatusError):
        handler.execute(
            lambda: (_ for _ in ()).throw(_StatusError("503", status_code=503)),
            provider="groq",
            model="m",
            operation_name="deadline-exceeded",
            max_retries=3,
            base_delay=5.0,
            max_delay=10.0,
            deadline_monotonic=101.0,
        )
    assert sleeps == []
