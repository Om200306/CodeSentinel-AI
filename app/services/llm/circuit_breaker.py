from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from redis.exceptions import RedisError

from app.config import settings
from app.core.metrics import metrics_registry
from app.services.redis_service import get_redis_client

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CircuitState:
    failures: int = 0
    opened_until: float = 0.0
    reason: str = ""


class LLMCircuitBreaker:
    """Circuit breaker & credential health tracker with Redis coordination and memory fallback."""

    def __init__(
        self,
        *,
        redis_client_factory: Callable[[], Any] | None = None,
        clock_fn: Callable[[], float] = time.time,
    ) -> None:
        self._redis_factory = redis_client_factory or get_redis_client
        self._clock = clock_fn
        self._lock = threading.Lock()
        self._circuits: dict[str, CircuitState] = {}
        self._disabled_creds: dict[str, tuple[float, str]] = {}

    def reset_memory(self) -> None:
        with self._lock:
            self._circuits.clear()
            self._disabled_creds.clear()

    def _use_redis(self) -> bool:
        return (settings.LLM_RATE_LIMIT_BACKEND or "redis").strip().lower() == "redis"

    def is_credential_disabled(self, provider: str, credential_fp: str) -> tuple[bool, str | None]:
        now = self._clock()
        cred_key = f"codesentinel:llm:cred_disabled:{provider}:{credential_fp}"
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                raw = client.get(cred_key)
                if raw:
                    until_str, _, reason = str(raw).partition("|")
                    if float(until_str) > now:
                        return True, reason or "credential_disabled"
                    client.delete(cred_key)
                return False, None
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        mem_key = f"{provider}:{credential_fp}"
        with self._lock:
            entry = self._disabled_creds.get(mem_key)
            if entry is not None:
                until, reason = entry
                if until > now:
                    return True, reason
                self._disabled_creds.pop(mem_key, None)
        return False, None

    def disable_credentials(
        self,
        provider: str,
        credential_fp: str,
        *,
        duration_seconds: float = 900.0,
        reason: str = "auth_error",
    ) -> None:
        until = self._clock() + max(1.0, float(duration_seconds))
        cred_key = f"codesentinel:llm:cred_disabled:{provider}:{credential_fp}"
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                client.set(cred_key, f"{until}|{reason}", ex=max(1, int(duration_seconds) + 5))
                return
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        with self._lock:
            self._disabled_creds[f"{provider}:{credential_fp}"] = (until, reason)

    def is_available(
        self,
        provider: str,
        model: str,
        *,
        credential_fp: str | None = None,
    ) -> tuple[bool, str | None]:
        if credential_fp:
            cred_disabled, cred_reason = self.is_credential_disabled(provider, credential_fp)
            if cred_disabled:
                return False, cred_reason

        if not settings.LLM_CIRCUIT_BREAKER_ENABLED:
            return True, None

        now = self._clock()
        cb_key = f"codesentinel:llm:cb:{provider}:{model}"
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                raw = client.hgetall(cb_key)
                if raw:
                    opened_until = float(raw.get("opened_until") or 0.0)
                    if opened_until > now:
                        return False, str(raw.get("reason") or "circuit_open")
                return True, None
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        mem_key = f"{provider}:{model}"
        with self._lock:
            state = self._circuits.get(mem_key)
            if state and state.opened_until > now:
                return False, state.reason or "circuit_open"
        return True, None

    def record_success(self, provider: str, model: str) -> None:
        if not settings.LLM_CIRCUIT_BREAKER_ENABLED:
            return
        cb_key = f"codesentinel:llm:cb:{provider}:{model}"
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                client.delete(cb_key)
                return
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        with self._lock:
            self._circuits.pop(f"{provider}:{model}", None)

    def record_failure(
        self,
        provider: str,
        model: str,
        *,
        trip_immediately: bool = False,
        cooldown_seconds: float | None = None,
        reason: str = "failures",
    ) -> bool:
        """Record a failure and return True if the circuit breaker opened."""
        if not settings.LLM_CIRCUIT_BREAKER_ENABLED:
            return False

        threshold = max(1, int(settings.LLM_CIRCUIT_BREAKER_THRESHOLD))
        reset_secs = max(
            1.0,
            float(
                cooldown_seconds
                if cooldown_seconds is not None
                else settings.LLM_CIRCUIT_BREAKER_RESET_SECONDS
            ),
        )
        now = self._clock()
        cb_key = f"codesentinel:llm:cb:{provider}:{model}"

        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                failures = int(client.hincrby(cb_key, "failures", 1))
                opened = trip_immediately or failures >= threshold
                if opened:
                    opened_until = now + reset_secs
                    client.hset(
                        cb_key,
                        mapping={"opened_until": str(opened_until), "reason": reason},
                    )
                    client.expire(cb_key, max(10, int(reset_secs) + 60))
                    metrics_registry.record_circuit_breaker_trip(
                        provider=provider,
                        model=model,
                        reason=reason,
                    )
                    logger.warning(
                        "Circuit breaker opened for %s/%s for %.1fs (reason=%s, failures=%d)",
                        provider,
                        model,
                        reset_secs,
                        reason,
                        failures,
                    )
                else:
                    client.expire(cb_key, max(60, int(reset_secs) * 2))
                return opened
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        mem_key = f"{provider}:{model}"
        with self._lock:
            state = self._circuits.setdefault(mem_key, CircuitState())
            state.failures += 1
            opened = trip_immediately or state.failures >= threshold
            if opened:
                state.opened_until = now + reset_secs
                state.reason = reason
                metrics_registry.record_circuit_breaker_trip(
                    provider=provider,
                    model=model,
                    reason=reason,
                )
                logger.warning(
                    "Circuit breaker opened (local) for %s/%s for %.1fs (reason=%s, failures=%d)",
                    provider,
                    model,
                    reset_secs,
                    reason,
                    state.failures,
                )
            return opened


llm_circuit_breaker = LLMCircuitBreaker()
