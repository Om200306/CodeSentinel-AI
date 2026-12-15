import logging
import threading
import time
from collections import defaultdict
from typing import Any

from fastapi import Request
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.database.connection import check_database_connection
from app.services.redis_service import check_redis_connection, get_redis_client

logger = logging.getLogger(__name__)

_HISTOGRAM_BUCKETS: tuple[float, ...] = (
    0.01,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    15.0,
    60.0,
)

# Approximate blended USD per 1M tokens for observability cost estimation.
_APPROX_COST_PER_1K_TOKENS_USD: dict[str, float] = {
    "openai": 0.0015,
    "groq": 0.0005,
    "ollama": 0.0,
    "gemini": 0.0002,
}

_REDIS_COUNTERS_KEY = "codesentinel:metrics:counters"


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    escaped = ",".join(
        f'{k}="{str(v).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"'
        for k, v in labels
    )
    return f"{{{escaped}}}"


def _normalize_route_path(request: Request) -> str:
    route = request.scope.get("route")
    path_template = getattr(route, "path", None)
    if isinstance(path_template, str) and path_template:
        return path_template
    return request.url.path


class MetricsRegistry:
    """Thread-safe Prometheus exposition registry with optional Redis cross-process counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_buckets: dict[
            tuple[str, tuple[tuple[str, str], ...]], dict[float, int]
        ] = defaultdict(lambda: dict.fromkeys(_HISTOGRAM_BUCKETS, 0))
        self._hist_counts: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
        self._hist_sums: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._hist_buckets.clear()
            self._hist_counts.clear()
            self._hist_sums.clear()

    def inc_counter(
        self,
        name: str,
        value: float = 1.0,
        *,
        labels: dict[str, Any] | None = None,
        shared_in_redis: bool = False,
    ) -> None:
        label_tuple = tuple(sorted((k, str(v)) for k, v in (labels or {}).items()))
        with self._lock:
            self._counters[(name, label_tuple)] += float(value)

        if shared_in_redis:
            self._inc_redis_counter(name, label_tuple, float(value))

    def observe_histogram(
        self,
        name: str,
        value: float,
        *,
        labels: dict[str, Any] | None = None,
    ) -> None:
        label_tuple = tuple(sorted((k, str(v)) for k, v in (labels or {}).items()))
        numeric = max(0.0, float(value))
        with self._lock:
            buckets = self._hist_buckets[(name, label_tuple)]
            for bound in _HISTOGRAM_BUCKETS:
                if numeric <= bound:
                    buckets[bound] += 1
            self._hist_counts[(name, label_tuple)] += 1
            self._hist_sums[(name, label_tuple)] += numeric

    def record_http_request(
        self,
        *,
        method: str,
        path: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        labels = {"method": method, "path": path, "status": str(status_code)}
        self.inc_counter("codesentinel_http_requests_total", 1.0, labels=labels)
        if status_code >= 400:
            self.inc_counter("codesentinel_http_errors_total", 1.0, labels=labels)
        self.observe_histogram(
            "codesentinel_http_request_duration_seconds",
            duration_seconds,
            labels={"method": method, "path": path},
        )

    def record_celery_task(
        self,
        *,
        task_name: str,
        status: str,
        duration_seconds: float,
    ) -> None:
        self.inc_counter(
            "codesentinel_celery_tasks_total",
            1.0,
            labels={"task_name": task_name, "status": status},
            shared_in_redis=True,
        )
        if status == "failure":
            self.inc_counter(
                "codesentinel_celery_task_failures_total",
                1.0,
                labels={"task_name": task_name},
                shared_in_redis=True,
            )
        self.observe_histogram(
            "codesentinel_celery_task_duration_seconds",
            duration_seconds,
            labels={"task_name": task_name},
        )

    def record_review_duration(self, *, review_type: str, duration_seconds: float) -> None:
        self.observe_histogram(
            "codesentinel_review_duration_seconds",
            duration_seconds,
            labels={"review_type": review_type},
        )

    def record_llm_rate_limit_wait(
        self,
        *,
        provider: str,
        model: str,
        wait_seconds: float,
        reason: str = "tpm",
    ) -> None:
        norm_provider = (provider or "unknown").lower()
        norm_model = model or "unknown"
        if wait_seconds > 0:
            self.inc_counter(
                "codesentinel_llm_rate_limit_waits_total",
                1.0,
                labels={"provider": norm_provider, "model": norm_model, "reason": reason},
                shared_in_redis=True,
            )
            self.observe_histogram(
                "codesentinel_llm_rate_limit_wait_seconds",
                wait_seconds,
                labels={"provider": norm_provider, "model": norm_model},
            )

    def record_llm_fallback(
        self,
        *,
        agent: str,
        from_provider: str,
        from_model: str,
        to_provider: str,
        to_model: str,
        reason: str,
    ) -> None:
        self.inc_counter(
            "codesentinel_llm_fallbacks_total",
            1.0,
            labels={
                "agent": agent or "unknown",
                "from_provider": (from_provider or "unknown").lower(),
                "to_provider": (to_provider or "unknown").lower(),
                "reason": reason or "error",
            },
            shared_in_redis=True,
        )

    def record_llm_retry(
        self,
        *,
        provider: str,
        model: str,
        category: str,
    ) -> None:
        self.inc_counter(
            "codesentinel_llm_retries_total",
            1.0,
            labels={
                "provider": (provider or "unknown").lower(),
                "model": model or "unknown",
                "category": category or "transient",
            },
            shared_in_redis=True,
        )

    def record_llm_concurrency_timeout(
        self,
        *,
        provider: str,
        model: str,
        reason: str,
    ) -> None:
        self.inc_counter(
            "codesentinel_llm_concurrency_timeouts_total",
            1.0,
            labels={
                "provider": (provider or "unknown").lower(),
                "model": model or "unknown",
                "reason": reason or "concurrency_global",
            },
            shared_in_redis=True,
        )

    def record_llm_queue_wait(
        self,
        *,
        provider: str,
        model: str,
        wait_seconds: float,
        reason: str = "concurrency_global",
    ) -> None:
        if wait_seconds > 0:
            self.inc_counter(
                "codesentinel_llm_queue_waits_total",
                1.0,
                labels={
                    "provider": (provider or "unknown").lower(),
                    "model": model or "unknown",
                    "reason": reason,
                },
                shared_in_redis=True,
            )
            self.observe_histogram(
                "codesentinel_llm_queue_wait_seconds",
                wait_seconds,
                labels={
                    "provider": (provider or "unknown").lower(),
                    "model": model or "unknown",
                },
            )

    def record_llm_structured_output_failure(
        self,
        *,
        provider: str,
        model: str,
        error_type: str = "json_validate_failed",
    ) -> None:
        self.inc_counter(
            "codesentinel_llm_structured_output_failures_total",
            1.0,
            labels={
                "provider": (provider or "unknown").lower(),
                "model": model or "unknown",
                "error_type": error_type,
            },
            shared_in_redis=True,
        )

    def record_llm_json_repair(
        self,
        *,
        provider: str,
        model: str,
        outcome: str,
    ) -> None:
        self.inc_counter(
            "codesentinel_llm_json_repairs_total",
            1.0,
            labels={
                "provider": (provider or "unknown").lower(),
                "model": model or "unknown",
                "outcome": outcome,
            },
            shared_in_redis=True,
        )

    def record_llm_429(
        self,
        *,
        provider: str,
        model: str,
    ) -> None:
        self.inc_counter(
            "codesentinel_llm_rate_limit_429_total",
            1.0,
            labels={
                "provider": (provider or "unknown").lower(),
                "model": model or "unknown",
            },
            shared_in_redis=True,
        )

    def record_llm_provider_duration(
        self,
        *,
        provider: str,
        model: str,
        duration_seconds: float,
    ) -> None:
        self.observe_histogram(
            "codesentinel_llm_provider_request_duration_seconds",
            duration_seconds,
            labels={
                "provider": (provider or "unknown").lower(),
                "model": model or "unknown",
            },
        )

    def record_rag_indexing(
        self,
        *,
        status: str,
        duration_seconds: float,
        embedded_chunks: int = 0,
        stage_durations: dict[str, float] | None = None,
    ) -> None:
        self.inc_counter(
            "codesentinel_rag_indexing_total",
            1.0,
            labels={"status": status or "unknown"},
            shared_in_redis=True,
        )
        self.observe_histogram(
            "codesentinel_rag_indexing_duration_seconds",
            duration_seconds,
            labels={"status": status or "unknown"},
        )
        if embedded_chunks > 0:
            self.inc_counter(
                "codesentinel_rag_embedded_chunks_total",
                float(embedded_chunks),
                shared_in_redis=True,
            )
        for stage, duration in (stage_durations or {}).items():
            self.observe_histogram(
                "codesentinel_rag_indexing_stage_duration_seconds",
                duration,
                labels={"stage": stage, "status": status or "unknown"},
            )

    def record_circuit_breaker_trip(
        self,
        *,
        provider: str,
        model: str,
        reason: str,
    ) -> None:
        self.inc_counter(
            "codesentinel_llm_circuit_breaker_trips_total",
            1.0,
            labels={
                "provider": (provider or "unknown").lower(),
                "model": model or "unknown",
                "reason": reason or "failures",
            },
            shared_in_redis=True,
        )

    def record_llm_call(
        self,
        *,
        provider: str,
        model: str,
        duration_seconds: float,
        ok: bool,
        usage: dict[str, int] | None = None,
    ) -> None:
        norm_provider = (provider or "unknown").lower()
        norm_model = model or "unknown"
        self.inc_counter(
            "codesentinel_llm_requests_total",
            1.0,
            labels={
                "provider": norm_provider,
                "model": norm_model,
                "status": "ok" if ok else "error",
            },
            shared_in_redis=True,
        )
        self.observe_histogram(
            "codesentinel_llm_request_duration_seconds",
            duration_seconds,
            labels={"provider": norm_provider, "model": norm_model},
        )
        if usage:
            for token_type in ("input", "output", "total"):
                key = f"{token_type}_tokens"
                amount = int(usage.get(key) or 0)
                if amount > 0:
                    self.inc_counter(
                        "codesentinel_llm_tokens_total",
                        float(amount),
                        labels={
                            "provider": norm_provider,
                            "model": norm_model,
                            "token_type": token_type,
                        },
                        shared_in_redis=True,
                    )
            total_tokens = int(usage.get("total_tokens") or 0)
            if total_tokens > 0:
                rate = _APPROX_COST_PER_1K_TOKENS_USD.get(norm_provider, 0.0)
                est_cost = (total_tokens / 1000.0) * rate
                if est_cost > 0:
                    self.inc_counter(
                        "codesentinel_llm_estimated_cost_usd_total",
                        est_cost,
                        labels={"provider": norm_provider, "model": norm_model},
                        shared_in_redis=True,
                    )

    def render_prometheus(self) -> str:
        """Render all metrics and live dependency gauges in Prometheus 0.0.4 text format."""
        lines: list[str] = []

        # Merge Redis-shared counters (e.g. from Celery workers) without overwriting local counters.
        merged_counters = self._collect_merged_counters()

        counters_by_name: dict[str, list[tuple[tuple[tuple[str, str], ...], float]]] = defaultdict(list)
        for (name, labels), val in sorted(merged_counters.items()):
            counters_by_name[name].append((labels, val))

        for name, entries in sorted(counters_by_name.items()):
            lines.append(f"# TYPE {name} counter")
            for labels, val in entries:
                lines.append(f"{name}{_format_labels(labels)} {val:g}")

        with self._lock:
            hist_keys = sorted(self._hist_counts.keys())
            hist_snapshot = [
                (
                    name,
                    labels,
                    dict(self._hist_buckets[(name, labels)]),
                    self._hist_counts[(name, labels)],
                    self._hist_sums[(name, labels)],
                )
                for name, labels in hist_keys
            ]

        emitted_hist_types: set[str] = set()
        for name, labels, buckets, count, total_sum in hist_snapshot:
            if name not in emitted_hist_types:
                lines.append(f"# TYPE {name} histogram")
                emitted_hist_types.add(name)
            for bound in _HISTOGRAM_BUCKETS:
                b_labels = tuple(sorted((*labels, ("le", str(bound)))))
                lines.append(f"{name}_bucket{_format_labels(b_labels)} {buckets.get(bound, 0)}")
            inf_labels = tuple(sorted((*labels, ("le", "+Inf"))))
            lines.append(f"{name}_bucket{_format_labels(inf_labels)} {count}")
            lines.append(f"{name}_sum{_format_labels(labels)} {total_sum:.6f}")
            lines.append(f"{name}_count{_format_labels(labels)} {count}")

        # Live dependency health & Redis queue length gauges
        db_up = self._safe_check_db()
        redis_up, queue_lengths, dlq_len = self._safe_check_redis_and_queue()
        lines.append("# TYPE codesentinel_dependency_up gauge")
        lines.append(f'codesentinel_dependency_up{{dependency="database"}} {1 if db_up else 0}')
        lines.append(f'codesentinel_dependency_up{{dependency="redis"}} {1 if redis_up else 0}')
        lines.append("# TYPE codesentinel_celery_queue_length gauge")
        for q_name, q_len in queue_lengths.items():
            lines.append(f'codesentinel_celery_queue_length{{queue="{q_name}"}} {q_len}')
        lines.append("# TYPE codesentinel_celery_dlq_length gauge")
        lines.append(f"codesentinel_celery_dlq_length {dlq_len}")

        return "\n".join(lines) + "\n"

    def _collect_merged_counters(self) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
        with self._lock:
            merged = dict(self._counters)

        client = None
        try:
            client = get_redis_client()
            raw = client.hgetall(_REDIS_COUNTERS_KEY)
            for field_key, raw_val in raw.items():
                if "|" not in field_key:
                    continue
                name, label_str = field_key.split("|", 1)
                pairs: list[tuple[str, str]] = []
                if label_str:
                    for part in label_str.split(";"):
                        if "=" in part:
                            k, v = part.split("=", 1)
                            pairs.append((k, v))
                key = (name, tuple(sorted(pairs)))
                merged[key] = max(merged.get(key, 0.0), float(raw_val))
        except (RedisError, RuntimeError, ValueError):
            pass
        finally:
            if client is not None:
                client.close()

        return merged

    @staticmethod
    def _inc_redis_counter(
        name: str,
        label_tuple: tuple[tuple[str, str], ...],
        amount: float,
    ) -> None:
        label_str = ";".join(f"{k}={v}" for k, v in label_tuple)
        field_key = f"{name}|{label_str}"
        client = None
        try:
            client = get_redis_client()
            client.hincrbyfloat(_REDIS_COUNTERS_KEY, field_key, amount)
        except (RedisError, RuntimeError):
            pass
        finally:
            if client is not None:
                client.close()

    @staticmethod
    def _safe_check_db() -> bool:
        try:
            return bool(check_database_connection())
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _safe_check_redis_and_queue() -> tuple[bool, dict[str, int], int]:
        queues = ("celery", "reviews", "sandbox", "health")
        client = None
        try:
            client = get_redis_client()
            ok = bool(check_redis_connection(client))
            if not ok:
                return False, {q: 0 for q in queues}, 0
            lengths = {q: int(client.llen(q)) for q in queues}
            dlq_len = int(client.llen("codesentinel:celery:dlq"))
            return True, lengths, dlq_len
        except Exception:  # noqa: BLE001
            return False, {q: 0 for q in queues}, 0
        finally:
            if client is not None:
                client.close()


metrics_registry = MetricsRegistry()


class MetricsMiddleware(BaseHTTPMiddleware):
    """Record HTTP request count, error count, and latency histogram."""

    async def dispatch(self, request: Request, call_next: Any):
        if not settings.METRICS_ENABLED or request.url.path == "/metrics":
            return await call_next(request)

        started = time.monotonic()
        response = await call_next(request)
        duration = time.monotonic() - started
        route_path = _normalize_route_path(request)
        metrics_registry.record_http_request(
            method=request.method,
            path=route_path,
            status_code=response.status_code,
            duration_seconds=duration,
        )
        return response
