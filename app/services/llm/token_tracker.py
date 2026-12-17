from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from app.config import settings
from app.core.logging import get_log_context
from app.core.metrics import metrics_registry
from app.services.llm.providers.base import ModelSpec

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class LLMCallRecord:
    """Telemetry record for one logical LLM invocation."""

    event: str
    agent: str
    provider: str
    model: str
    estimated_input_tokens: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    remaining_budget: int | None
    rate_limit_wait_seconds: float
    retry_count: int
    fallback_used: bool
    fallback_from: str | None
    duration_ms: float
    status: str
    estimated_cost_usd: float
    queue_wait_seconds: float = 0.0
    provider_duration_ms: float = 0.0
    repair_attempts: int = 0
    structured_output_failures: int = 0
    fallback_attempts: int = 0
    job_id: str | None = None
    user_id: int | None = None
    review_id: int | None = None
    error_category: str | None = None
    provider_status: str = "ok"
    usage_source: str = "provider"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "event": self.event,
            "agent": self.agent,
            "provider": self.provider,
            "model": self.model,
            "estimated_input_tokens": self.estimated_input_tokens,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "remaining_budget": self.remaining_budget,
            "queue_wait_seconds": round(self.queue_wait_seconds, 3),
            "rate_limit_wait_seconds": round(self.rate_limit_wait_seconds, 3),
            "provider_duration_ms": round(self.provider_duration_ms, 2),
            "retry_count": self.retry_count,
            "repair_attempts": self.repair_attempts,
            "structured_output_failures": self.structured_output_failures,
            "fallback_attempts": self.fallback_attempts,
            "fallback_used": self.fallback_used,
            "duration_ms": round(self.duration_ms, 2),
            "status": self.status,
            "estimated_cost_usd": round(self.estimated_cost_usd, 6),
        }
        if self.fallback_from:
            payload["fallback_from"] = self.fallback_from
        if self.job_id is not None:
            payload["job_id"] = self.job_id
        if self.user_id is not None:
            payload["user_id"] = self.user_id
        if self.review_id is not None:
            payload["review_id"] = self.review_id
        if self.error_category is not None:
            payload["error_category"] = self.error_category
        if self.provider_status != "ok":
            payload["provider_status"] = self.provider_status
        if self.usage_source != "provider":
            payload["usage_source"] = self.usage_source
        return payload


@dataclass
class TokenUsageAccumulator:
    """Thread-safe accumulator attached to a workflow execution scope."""

    _lock: threading.Lock = field(default_factory=threading.Lock)
    records: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    fallback_count: int = 0
    fallback_attempts: int = 0
    retry_count: int = 0
    repair_attempts: int = 0
    structured_output_failures: int = 0
    queue_wait_seconds: float = 0.0
    rate_limit_wait_seconds: float = 0.0
    provider_duration_ms: float = 0.0

    def add(self, record: LLMCallRecord) -> None:
        with self._lock:
            self.records.append(record.to_dict())
            self.input_tokens += record.input_tokens
            self.output_tokens += record.output_tokens
            self.total_tokens += record.total_tokens
            self.estimated_cost_usd += record.estimated_cost_usd
            self.retry_count += record.retry_count
            self.repair_attempts += record.repair_attempts
            self.structured_output_failures += record.structured_output_failures
            self.queue_wait_seconds += record.queue_wait_seconds
            self.rate_limit_wait_seconds += record.rate_limit_wait_seconds
            self.provider_duration_ms += record.provider_duration_ms
            self.fallback_attempts += record.fallback_attempts
            if record.fallback_used:
                self.fallback_count += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "calls": len(self.records),
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "total_tokens": self.total_tokens,
                "estimated_cost_usd": round(self.estimated_cost_usd, 6),
                "fallback_count": self.fallback_count,
                "fallback_attempts": self.fallback_attempts,
                "retry_count": self.retry_count,
                "repair_attempts": self.repair_attempts,
                "structured_output_failures": self.structured_output_failures,
                "queue_wait_seconds": round(self.queue_wait_seconds, 3),
                "rate_limit_wait_seconds": round(self.rate_limit_wait_seconds, 3),
                "provider_duration_ms": round(self.provider_duration_ms, 2),
                "records": list(self.records),
            }


_TRACKER_CTX: contextvars.ContextVar[TokenUsageAccumulator | None] = contextvars.ContextVar(
    "codesentinel_llm_token_accumulator",
    default=None,
)


@contextlib.contextmanager
def track_llm_usage_scope() -> Iterator[TokenUsageAccumulator]:
    """Bind a per-review/per-job TokenUsageAccumulator in the active execution context."""
    acc = TokenUsageAccumulator()
    tok = _TRACKER_CTX.set(acc)
    try:
        yield acc
    finally:
        _TRACKER_CTX.reset(tok)


def compute_estimated_cost(spec: ModelSpec | None, input_tokens: int, output_tokens: int) -> float:
    if spec is None:
        return 0.0
    return (max(0, input_tokens) / 1000.0) * spec.cost_per_1k_input_usd + (
        max(0, output_tokens) / 1000.0
    ) * spec.cost_per_1k_output_usd


class TokenTracker:
    """Centralized token tracking, Prometheus metrics emission, and structured JSON logging."""

    def record(
        self,
        *,
        agent: str,
        provider: str,
        model: str,
        spec: ModelSpec | None,
        estimated_input_tokens: int,
        usage: dict[str, int] | None,
        remaining_budget: int | None,
        rate_limit_wait_seconds: float,
        retry_count: int,
        fallback_used: bool,
        fallback_from: str | None,
        duration_ms: float,
        status: str,
        queue_wait_seconds: float = 0.0,
        provider_duration_ms: float = 0.0,
        repair_attempts: int = 0,
        structured_output_failures: int = 0,
        fallback_attempts: int = 0,
        cost_override_usd: float | None = None,
        error_category: str | None = None,
        provider_status: str = "ok",
        usage_source: str = "provider",
    ) -> LLMCallRecord:
        in_tok = int((usage or {}).get("input_tokens") or (usage or {}).get("prompt_tokens") or 0)
        out_tok = int((usage or {}).get("output_tokens") or (usage or {}).get("completion_tokens") or 0)
        tot_tok = int((usage or {}).get("total_tokens") or (in_tok + out_tok))
        cost_usd = (
            float(cost_override_usd)
            if cost_override_usd is not None
            else compute_estimated_cost(spec, in_tok, out_tok)
        )

        ctx = get_log_context()
        record = LLMCallRecord(
            event="llm_request_completed",
            agent=agent or "unknown",
            provider=(provider or "unknown").lower(),
            model=model or "unknown",
            estimated_input_tokens=max(0, int(estimated_input_tokens)),
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            remaining_budget=remaining_budget,
            queue_wait_seconds=max(0.0, float(queue_wait_seconds)),
            rate_limit_wait_seconds=max(0.0, float(rate_limit_wait_seconds)),
            provider_duration_ms=max(0.0, float(provider_duration_ms)),
            retry_count=max(0, int(retry_count)),
            repair_attempts=max(0, int(repair_attempts)),
            structured_output_failures=max(0, int(structured_output_failures)),
            fallback_attempts=max(0, int(fallback_attempts)),
            fallback_used=bool(fallback_used),
            fallback_from=fallback_from,
            duration_ms=max(0.0, float(duration_ms)),
            status=status,
            estimated_cost_usd=cost_usd,
            job_id=ctx.get("job_id"),
            user_id=ctx.get("user_id"),
            review_id=ctx.get("review_id"),
            error_category=error_category,
            provider_status=provider_status,
            usage_source=usage_source,
        )

        if settings.LLM_TOKEN_TRACKING_ENABLED:
            acc = _TRACKER_CTX.get()
            if acc is not None:
                acc.add(record)

            metrics_registry.record_llm_call(
                provider=record.provider,
                model=record.model,
                duration_seconds=record.duration_ms / 1000.0,
                ok=(status == "success"),
                usage={
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": tot_tok,
                }
                if tot_tok > 0
                else None,
            )

            logger.info(json.dumps(record.to_dict(), ensure_ascii=False))

        return record


token_tracker = TokenTracker()
