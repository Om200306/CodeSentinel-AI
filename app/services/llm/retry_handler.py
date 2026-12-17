from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from app.config import settings
from app.core.metrics import metrics_registry
from app.services.llm.exceptions import (
    ClassifiedLLMError,
    LLMErrorCategory,
    classify_llm_error,
    is_fatal_cancellation_error,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass(slots=True)
class RetryOutcome:
    """Result metadata from executing an operation with bounded retries."""

    attempts: int
    total_sleep_seconds: float
    rate_limit_sleep_seconds: float = 0.0


def compute_backoff_delay(
    attempt: int,
    *,
    base_delay: float,
    max_delay: float,
    retry_after_seconds: float | None = None,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> float:
    """Compute bounded retry delay using Retry-After when present or exponential backoff + jitter."""
    if retry_after_seconds is not None and retry_after_seconds > 0:
        jitter = jitter_fn(0.0, min(0.5, retry_after_seconds * 0.1))
        return min(max_delay, max(0.05, retry_after_seconds + jitter))

    exp_delay = min(max_delay, max(0.0, base_delay) * (2**attempt))
    if exp_delay <= 0:
        return 0.0
    # Equal jitter: [0.5 * exp_delay, exp_delay] avoids zero-sleep storms while spreading load.
    half = exp_delay * 0.5
    return min(max_delay, max(0.05, jitter_fn(half, exp_delay)))


class RetryHandler:
    """Intelligent retry coordinator with exponential backoff, jitter, Retry-After, and deadlines."""

    def __init__(
        self,
        *,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        jitter_fn: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._jitter = jitter_fn

    def execute(
        self,
        fn: Callable[[], T],
        *,
        provider: str,
        model: str,
        operation_name: str,
        max_retries: int | None = None,
        base_delay: float | None = None,
        max_delay: float | None = None,
        deadline_monotonic: float | None = None,
        on_rate_limit: Callable[[float], None] | None = None,
        on_classified_error: Callable[[ClassifiedLLMError], None] | None = None,
        attempts_out: dict[str, int] | None = None,
    ) -> tuple[T, RetryOutcome]:
        """Run `fn()` with classified bounded retries and overall deadline enforcement."""
        retries = (
            max(0, int(settings.LLM_MAX_RETRIES))
            if max_retries is None
            else max(0, int(max_retries))
        )
        base = (
            max(0.0, float(settings.LLM_RETRY_BASE_DELAY_SECONDS))
            if base_delay is None
            else max(0.0, float(base_delay))
        )
        cap = (
            max(base, float(settings.LLM_RETRY_MAX_DELAY_SECONDS))
            if max_delay is None
            else max(base, float(max_delay))
        )

        total_sleep = 0.0
        rate_limit_sleep = 0.0
        for attempt in range(retries + 1):
            if attempts_out is not None:
                attempts_out["attempts"] = attempt + 1
            try:
                result = fn()
                return result, RetryOutcome(
                    attempts=attempt + 1,
                    total_sleep_seconds=total_sleep,
                    rate_limit_sleep_seconds=rate_limit_sleep,
                )
            except Exception as exc:
                if is_fatal_cancellation_error(exc):
                    raise
                classified = classify_llm_error(exc, provider=provider, model=model)
                if on_classified_error is not None:
                    on_classified_error(classified)

                if (
                    classified.category == LLMErrorCategory.RATE_LIMIT
                    and classified.retry_after_seconds is not None
                    and classified.retry_after_seconds > 0
                    and on_rate_limit is not None
                ):
                    on_rate_limit(classified.retry_after_seconds)

                if not classified.retryable or attempt >= retries:
                    raise

                # If provider supplied a Retry-After larger than max_delay on a 429, allow fallback immediately.
                if (
                    classified.category == LLMErrorCategory.RATE_LIMIT
                    and classified.retry_after_seconds is not None
                    and classified.retry_after_seconds > cap
                ):
                    logger.warning(
                        "%s (%s/%s) Retry-After %.2fs exceeds max retry delay %.2fs; escalating for fallback",
                        operation_name,
                        provider,
                        model,
                        classified.retry_after_seconds,
                        cap,
                    )
                    raise

                delay = compute_backoff_delay(
                    attempt,
                    base_delay=base,
                    max_delay=cap,
                    retry_after_seconds=classified.retry_after_seconds,
                    jitter_fn=self._jitter,
                )

                if deadline_monotonic is not None:
                    remaining = deadline_monotonic - self._clock()
                    if remaining <= 0 or delay > remaining:
                        logger.warning(
                            "%s (%s/%s) retry delay %.2fs exceeds remaining deadline %.2fs; stopping retries",
                            operation_name,
                            provider,
                            model,
                            delay,
                            max(0.0, remaining),
                        )
                        raise

                if classified.category == LLMErrorCategory.RATE_LIMIT and on_rate_limit is not None:
                    on_rate_limit(delay)

                metrics_registry.record_llm_retry(
                    provider=provider,
                    model=model,
                    category=classified.category.value,
                )
                logger.warning(
                    "%s (%s/%s) hit %s on attempt %d/%d; retrying in %.2fs",
                    operation_name,
                    provider,
                    model,
                    classified.category.value,
                    attempt + 1,
                    retries + 1,
                    delay,
                )
                if delay > 0:
                    self._sleep(delay)
                    total_sleep += delay
                    if classified.category == LLMErrorCategory.RATE_LIMIT:
                        rate_limit_sleep += delay

        raise RuntimeError(f"{operation_name} exhausted retries unexpectedly")
