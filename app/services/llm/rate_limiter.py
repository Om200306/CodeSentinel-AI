from __future__ import annotations

import contextlib
import logging
import random
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from redis.exceptions import RedisError

from app.config import settings
from app.core.metrics import metrics_registry
from app.services.llm.exceptions import (
    LLMConcurrencyTimeoutError,
    LLMQuotaWaitTimeoutError,
    parse_retry_after_value,
)
from app.services.llm.providers.base import ModelSpec
from app.services.redis_service import get_redis_client

logger = logging.getLogger(__name__)

_TRY_ACQUIRE_LUA = """
local rpm_key = KEYS[1]
local tpm_ts_key = KEYS[2]
local tpm_val_key = KEYS[3]
local cooldown_key = KEYS[4]
local rpd_key = KEYS[5]
local tpd_key = KEYS[6]
local conc_global_key = KEYS[7]
local conc_prov_key = KEYS[8]
local conc_model_key = KEYS[9]

local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local req_id = ARGV[3]
local est_tokens = tonumber(ARGV[4])
local rpm_limit = tonumber(ARGV[5])
local tpm_limit = tonumber(ARGV[6])
local rpd_limit = tonumber(ARGV[7])
local tpd_limit = tonumber(ARGV[8])
local max_global_conc = tonumber(ARGV[9])
local max_prov_conc = tonumber(ARGV[10])
local max_model_conc = tonumber(ARGV[11])
local lease_ttl_ms = tonumber(ARGV[12])

local cutoff = now_ms - window_ms

-- 1. Check active provider/model cooldown
local cd_raw = redis.call('GET', cooldown_key)
if cd_raw then
    local cd_until = tonumber(cd_raw)
    if cd_until and cd_until > now_ms then
        return {0, 'cooldown', math.ceil(cd_until - now_ms), 0, 0}
    end
end

-- 2. Prune expired sliding-window RPM/TPM entries
redis.call('ZREMRANGEBYSCORE', rpm_key, '-inf', cutoff)
local expired_tpm = redis.call('ZRANGEBYSCORE', tpm_ts_key, '-inf', cutoff)
if #expired_tpm > 0 then
    redis.call('ZREMRANGEBYSCORE', tpm_ts_key, '-inf', cutoff)
    for idx = 1, #expired_tpm, 500 do
        local last_idx = math.min(idx + 499, #expired_tpm)
        redis.call('HDEL', tpm_val_key, unpack(expired_tpm, idx, last_idx))
    end
end

-- 3. Prune expired concurrency leases
redis.call('ZREMRANGEBYSCORE', conc_global_key, '-inf', now_ms)
redis.call('ZREMRANGEBYSCORE', conc_prov_key, '-inf', now_ms)
redis.call('ZREMRANGEBYSCORE', conc_model_key, '-inf', now_ms)

local used_rpm = redis.call('ZCARD', rpm_key)
local used_tpm = 0
local all_vals = redis.call('HVALS', tpm_val_key)
for _, v in ipairs(all_vals) do
    used_tpm = used_tpm + (tonumber(v) or 0)
end

-- 4. Check distributed concurrency limits
if redis.call('ZCARD', conc_global_key) >= max_global_conc then
    return {0, 'concurrency_global', 250, used_tpm, used_rpm}
end
if redis.call('ZCARD', conc_prov_key) >= max_prov_conc then
    return {0, 'concurrency_provider', 250, used_tpm, used_rpm}
end
if redis.call('ZCARD', conc_model_key) >= max_model_conc then
    return {0, 'concurrency_model', 250, used_tpm, used_rpm}
end

-- 5. Check daily RPD / TPD exhaustion
if rpd_limit > 0 then
    local used_rpd = tonumber(redis.call('GET', rpd_key) or '0')
    if used_rpd + 1 > rpd_limit then
        return {0, 'daily_exhausted', 0, used_tpm, used_rpm}
    end
end
if tpd_limit > 0 then
    local used_tpd = tonumber(redis.call('GET', tpd_key) or '0')
    if used_tpd + est_tokens > tpd_limit then
        return {0, 'daily_exhausted', 0, used_tpm, used_rpm}
    end
end

-- 6. Check RPM
if rpm_limit > 0 and used_rpm + 1 > rpm_limit then
    local oldest = redis.call('ZRANGE', rpm_key, 0, 0, 'WITHSCORES')
    local wait_ms = 500
    if oldest and #oldest >= 2 then
        wait_ms = math.max(100, (tonumber(oldest[2]) + window_ms) - now_ms)
    end
    return {0, 'rpm', math.ceil(wait_ms), used_tpm, used_rpm}
end

-- 7. Check TPM
if tpm_limit > 0 and used_tpm + est_tokens > tpm_limit then
    if used_tpm == 0 and est_tokens > tpm_limit then
        return {0, 'request_exceeds_tpm', 0, used_tpm, used_rpm}
    end
    local needed = (used_tpm + est_tokens) - tpm_limit
    local freed = 0
    local entries = redis.call('ZRANGE', tpm_ts_key, 0, -1, 'WITHSCORES')
    local wait_ms = 500
    for i = 1, #entries, 2 do
        local entry_id = entries[i]
        local entry_ts = tonumber(entries[i + 1])
        local entry_tok = tonumber(redis.call('HGET', tpm_val_key, entry_id) or '0')
        freed = freed + entry_tok
        if freed >= needed then
            wait_ms = math.max(100, (entry_ts + window_ms) - now_ms)
            break
        end
    end
    return {0, 'tpm', math.ceil(wait_ms), used_tpm, used_rpm}
end

-- 8. Reserve capacity & concurrency leases atomically
redis.call('ZADD', rpm_key, now_ms, req_id)
redis.call('PEXPIRE', rpm_key, window_ms * 2)

redis.call('ZADD', tpm_ts_key, now_ms, req_id)
redis.call('HSET', tpm_val_key, req_id, est_tokens)
redis.call('PEXPIRE', tpm_ts_key, window_ms * 2)
redis.call('PEXPIRE', tpm_val_key, window_ms * 2)

if rpd_limit > 0 then
    redis.call('INCRBY', rpd_key, 1)
    redis.call('EXPIRE', rpd_key, 90000)
end
if tpd_limit > 0 then
    redis.call('INCRBY', tpd_key, est_tokens)
    redis.call('EXPIRE', tpd_key, 90000)
end

local lease_exp = now_ms + lease_ttl_ms
redis.call('ZADD', conc_global_key, lease_exp, req_id)
redis.call('PEXPIRE', conc_global_key, lease_ttl_ms + 10000)
redis.call('ZADD', conc_prov_key, lease_exp, req_id)
redis.call('PEXPIRE', conc_prov_key, lease_ttl_ms + 10000)
redis.call('ZADD', conc_model_key, lease_exp, req_id)
redis.call('PEXPIRE', conc_model_key, lease_ttl_ms + 10000)

return {1, 'ok', 0, used_tpm + est_tokens, used_rpm + 1}
"""

_RECONCILE_LUA = """
local rpm_key = KEYS[1]
local tpm_ts_key = KEYS[2]
local tpm_val_key = KEYS[3]
local tpd_key = KEYS[4]
local rpd_key = KEYS[5]

local req_id = ARGV[1]
local actual_tokens = tonumber(ARGV[2])
local refund = tonumber(ARGV[3])
local has_tpd = tonumber(ARGV[4])
local has_rpd = tonumber(ARGV[5])

local prev_raw = redis.call('HGET', tpm_val_key, req_id)
local prev_tokens = tonumber(prev_raw or '0')

if refund == 1 then
    redis.call('ZREM', rpm_key, req_id)
    redis.call('ZREM', tpm_ts_key, req_id)
    redis.call('HDEL', tpm_val_key, req_id)
    if has_rpd == 1 then
        local cur_rpd = tonumber(redis.call('GET', rpd_key) or '0')
        if cur_rpd > 0 then
            redis.call('DECRBY', rpd_key, 1)
        end
    end
    if has_tpd == 1 and prev_tokens > 0 then
        local cur_tpd = tonumber(redis.call('GET', tpd_key) or '0')
        local next_tpd = math.max(0, cur_tpd - prev_tokens)
        redis.call('SET', tpd_key, next_tpd, 'KEEPTTL')
    end
    return 1
end

if prev_raw ~= false then
    redis.call('HSET', tpm_val_key, req_id, actual_tokens)
end
if has_tpd == 1 and prev_raw ~= false then
    local delta = actual_tokens - prev_tokens
    if delta ~= 0 then
        local cur_tpd = tonumber(redis.call('GET', tpd_key) or '0')
        local next_tpd = math.max(0, cur_tpd + delta)
        redis.call('SET', tpd_key, next_tpd, 'KEEPTTL')
    end
end
return 1
"""

_RELEASE_LEASE_LUA = """
local conc_global_key = KEYS[1]
local conc_prov_key = KEYS[2]
local conc_model_key = KEYS[3]
local req_id = ARGV[1]

redis.call('ZREM', conc_global_key, req_id)
redis.call('ZREM', conc_prov_key, req_id)
redis.call('ZREM', conc_model_key, req_id)
return 1
"""


@dataclass(slots=True)
class RateLimitReservation:
    """Active token & concurrency reservation acquired before invoking an LLM."""

    reservation_id: str
    provider: str
    model: str
    quota_scope: str
    estimated_tokens: int
    tpm_limit: int
    rpm_limit: int
    tpd_limit: int | None
    rpd_limit: int | None
    used_tpm_after_reserve: int
    used_rpm_after_reserve: int
    wait_seconds: float
    backend: str
    day_bucket: str
    queue_wait_seconds: float = 0.0
    reconciled: bool = False
    released: bool = False

    @property
    def remaining_tpm_budget(self) -> int:
        return max(0, self.tpm_limit - self.used_tpm_after_reserve)


class DistributedLLMRateLimiter:
    """Redis-backed distributed sliding-window TPM/RPM/daily rate limiter & concurrency coordinator."""

    def __init__(
        self,
        *,
        redis_client_factory: Callable[[], Any] | None = None,
        clock_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._redis_factory = redis_client_factory or get_redis_client
        self._clock = clock_fn
        # Keep monotonic deadline math consistent with time.monotonic() callers while letting
        # tests inject a single fake clock_fn for both wall & monotonic time.
        self._monotonic = (
            monotonic_fn
            if monotonic_fn is not None
            else (time.monotonic if clock_fn is time.time else clock_fn)
        )
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        # In-memory fallback state when Redis is unavailable or backend="memory"
        self._mem_rpm: dict[str, deque[tuple[float, str]]] = {}
        self._mem_tpm: dict[str, deque[tuple[float, str, int]]] = {}
        self._mem_cooldowns: dict[str, float] = {}
        self._mem_daily_rpd: dict[str, int] = {}
        self._mem_daily_tpd: dict[str, int] = {}
        self._mem_leases_global: dict[str, float] = {}
        self._mem_leases_prov: dict[str, dict[str, float]] = {}
        self._mem_leases_model: dict[str, dict[str, float]] = {}
        self._mem_observed_limits: dict[str, tuple[float, int | None, int | None]] = {}
        self._lua_cache: dict[int, tuple[Any, Any, Any]] = {}

    def reset_memory(self) -> None:
        """Clear in-memory fallback state (primarily for tests)."""
        with self._lock:
            self._mem_rpm.clear()
            self._mem_tpm.clear()
            self._mem_cooldowns.clear()
            self._mem_daily_rpd.clear()
            self._mem_daily_tpd.clear()
            self._mem_leases_global.clear()
            self._mem_leases_prov.clear()
            self._mem_leases_model.clear()
            self._mem_observed_limits.clear()

    def _use_redis(self) -> bool:
        return (settings.LLM_RATE_LIMIT_BACKEND or "redis").strip().lower() == "redis"

    def _keys_for(self, spec: ModelSpec, day_bucket: str) -> list[str]:
        scope = spec.quota_scope
        return [
            f"codesentinel:llm:rpm:{spec.provider}:{scope}",
            f"codesentinel:llm:tpm_ts:{spec.provider}:{scope}",
            f"codesentinel:llm:tpm_vals:{spec.provider}:{scope}",
            f"codesentinel:llm:cooldown:{spec.provider}:{scope}",
            f"codesentinel:llm:rpd:{spec.provider}:{scope}:{day_bucket}",
            f"codesentinel:llm:tpd:{spec.provider}:{scope}:{day_bucket}",
            "codesentinel:llm:conc:global",
            f"codesentinel:llm:conc:prov:{spec.provider}",
            f"codesentinel:llm:conc:model:{spec.provider}:{spec.model_id}",
        ]

    def _get_lua_scripts(self, client: Any) -> tuple[Any, Any, Any]:
        cid = id(client)
        cached = self._lua_cache.get(cid)
        if cached is not None:
            return cached
        scripts = (
            client.register_script(_TRY_ACQUIRE_LUA),
            client.register_script(_RECONCILE_LUA),
            client.register_script(_RELEASE_LEASE_LUA),
        )
        if len(self._lua_cache) > 64:
            self._lua_cache.clear()
        self._lua_cache[cid] = scripts
        return scripts

    def set_cooldown(
        self,
        provider: str,
        quota_scope: str,
        delay_seconds: float,
    ) -> None:
        """Apply a distributed cooldown window for a provider/quota scope."""
        if delay_seconds <= 0:
            return
        now = self._clock()
        until_ms = int((now + delay_seconds) * 1000)
        key = f"codesentinel:llm:cooldown:{provider}:{quota_scope}"

        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                existing = client.get(key)
                if existing is not None:
                    until_ms = max(until_ms, int(existing))
                ttl_ms = max(1000, until_ms - int(now * 1000) + 1000)
                client.set(key, str(until_ms), px=ttl_ms)
                return
            except (RedisError, RuntimeError, ValueError) as exc:
                logger.warning("Redis cooldown write failed, using local fallback: %s", exc)
            finally:
                if client is not None:
                    client.close()

        with self._lock:
            mem_key = f"{provider}:{quota_scope}"
            self._mem_cooldowns[mem_key] = max(
                self._mem_cooldowns.get(mem_key, 0.0),
                now + delay_seconds,
            )

    def get_cooldown_remaining(self, provider: str, quota_scope: str) -> float:
        """Return remaining cooldown seconds for a provider/quota scope, or 0.0."""
        now = self._clock()
        key = f"codesentinel:llm:cooldown:{provider}:{quota_scope}"
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                raw = client.get(key)
                if raw is not None:
                    until_s = int(raw) / 1000.0
                    return max(0.0, until_s - now)
                return 0.0
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        with self._lock:
            mem_key = f"{provider}:{quota_scope}"
            return max(0.0, self._mem_cooldowns.get(mem_key, 0.0) - now)

    def observe_provider_headers(
        self,
        provider: str,
        quota_scope: str,
        headers: Any,
    ) -> None:
        """Respect provider rate-limit headers by setting proactive cooldowns when exhausted."""
        if not headers or not hasattr(headers, "get"):
            return

        lowered: dict[str, Any] = {}
        try:
            items = headers.items() if hasattr(headers, "items") else ()
            for k, v in items:
                lowered[str(k).lower()] = v
        except Exception:  # noqa: BLE001
            return

        def _get_hdr(name: str) -> Any:
            return lowered.get(name.lower()) if lowered else headers.get(name)

        retry_after = parse_retry_after_value(_get_hdr("retry-after"))
        if retry_after is not None and retry_after > 0:
            self.set_cooldown(provider, quota_scope, retry_after)

        rem_req_raw = _get_hdr("x-ratelimit-remaining-requests")
        reset_req = parse_retry_after_value(_get_hdr("x-ratelimit-reset-requests"))
        if rem_req_raw is not None:
            try:
                if int(float(rem_req_raw)) <= 0 and reset_req is not None and reset_req > 0:
                    self.set_cooldown(provider, quota_scope, reset_req)
            except (TypeError, ValueError):
                pass

        rem_tok_raw = _get_hdr("x-ratelimit-remaining-tokens")
        reset_tok = parse_retry_after_value(_get_hdr("x-ratelimit-reset-tokens"))
        if rem_tok_raw is not None:
            try:
                if int(float(rem_tok_raw)) < 200 and reset_tok is not None and reset_tok > 0:
                    self.set_cooldown(provider, quota_scope, reset_tok)
            except (TypeError, ValueError):
                pass

        obs_tpm: int | None = None
        obs_rpm: int | None = None
        for hdr_name in ("x-ratelimit-limit-tokens",):
            raw_val = _get_hdr(hdr_name)
            if raw_val is not None:
                try:
                    parsed_val = int(float(raw_val))
                    if parsed_val > 0:
                        obs_tpm = parsed_val
                except (TypeError, ValueError):
                    pass
        for hdr_name in ("x-ratelimit-limit-requests",):
            raw_val = _get_hdr(hdr_name)
            if raw_val is not None:
                try:
                    parsed_val = int(float(raw_val))
                    if parsed_val > 0:
                        obs_rpm = parsed_val
                except (TypeError, ValueError):
                    pass
        if obs_tpm is not None or obs_rpm is not None:
            self._record_observed_limits(provider, quota_scope, obs_tpm, obs_rpm)

    def _record_observed_limits(
        self,
        provider: str,
        quota_scope: str,
        obs_tpm: int | None,
        obs_rpm: int | None,
    ) -> None:
        now = self._clock()
        key = f"codesentinel:llm:obs_limits:{provider}:{quota_scope}"
        payload = f"{obs_tpm or 0}:{obs_rpm or 0}"
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                client.set(key, payload, ex=300)
                return
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()
        with self._lock:
            self._mem_observed_limits[f"{provider}:{quota_scope}"] = (now + 300.0, obs_tpm, obs_rpm)

    def get_effective_limits(self, spec: ModelSpec) -> tuple[int, int]:
        """Return (effective_tpm_limit, rpm_limit), incorporating observed provider headers if present."""
        tpm_limit = spec.effective_tpm_limit
        rpm_limit = max(1, int(spec.rpm_limit))
        now = self._clock()
        obs_tpm: int | None = None
        obs_rpm: int | None = None
        got_redis = False

        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                raw = client.get(f"codesentinel:llm:obs_limits:{spec.provider}:{spec.quota_scope}")
                got_redis = True
                if raw:
                    t_s, _, r_s = str(raw).partition(":")
                    obs_tpm = int(t_s) or None
                    obs_rpm = int(r_s) or None
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()
        if not got_redis:
            with self._lock:
                entry = self._mem_observed_limits.get(f"{spec.provider}:{spec.quota_scope}")
                if entry is not None and entry[0] > now:
                    _, obs_tpm, obs_rpm = entry

        if obs_tpm and obs_tpm > 0:
            ratio = max(0.1, min(1.0, float(spec.safety_ratio)))
            tpm_limit = max(500, int(obs_tpm * ratio))
        if obs_rpm and obs_rpm > 0:
            rpm_limit = max(1, obs_rpm)
        return tpm_limit, rpm_limit

    def _has_active_model_leases(self, spec: ModelSpec) -> bool:
        now = self._clock()
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                model_key = f"codesentinel:llm:conc:model:{spec.provider}:{spec.model_id}"
                client.zremrangebyscore(model_key, "-inf", int(now * 1000))
                return int(client.zcard(model_key)) > 0
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        model_key = f"{spec.provider}:{spec.model_id}"
        with self._lock:
            leases = self._mem_leases_model.get(model_key) or {}
            return any(exp > now for exp in leases.values())

    def get_usage_snapshot(self, spec: ModelSpec) -> tuple[int, int]:
        """Return current (used_tpm, used_rpm) in the sliding 60s window."""
        now = self._clock()
        day_bucket = datetime.fromtimestamp(now, tz=UTC).strftime("%Y%m%d")
        scope_key = f"{spec.provider}:{spec.quota_scope}"
        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                keys = self._keys_for(spec, day_bucket)
                cutoff_ms = int((now - 60.0) * 1000)
                client.zremrangebyscore(keys[0], "-inf", cutoff_ms)
                expired = client.zrangebyscore(keys[1], "-inf", cutoff_ms)
                if expired:
                    client.zremrangebyscore(keys[1], "-inf", cutoff_ms)
                    client.hdel(keys[2], *expired)
                used_rpm = int(client.zcard(keys[0]))
                vals = client.hvals(keys[2])
                used_tpm = sum(int(float(v)) for v in vals)
                return used_tpm, used_rpm
            except (RedisError, RuntimeError, ValueError):
                pass
            finally:
                if client is not None:
                    client.close()

        with self._lock:
            self._prune_memory_locked(scope_key, now)
            used_rpm = len(self._mem_rpm.get(scope_key, ()))
            used_tpm = sum(tok for _, _, tok in self._mem_tpm.get(scope_key, ()))
            return used_tpm, used_rpm

    def try_acquire(
        self,
        spec: ModelSpec,
        estimated_tokens: int,
        *,
        lease_ttl_seconds: float | None = None,
    ) -> tuple[RateLimitReservation | None, str, float]:
        """Attempt a single non-blocking atomic reservation.

        Returns ``(reservation_or_none, status_reason, recommended_wait_seconds)``.
        """
        est = max(1, int(estimated_tokens))
        now = self._clock()
        day_bucket = datetime.fromtimestamp(now, tz=UTC).strftime("%Y%m%d")
        req_id = uuid.uuid4().hex
        lease_ms = int((lease_ttl_seconds or (spec.timeout_seconds + 30.0)) * 1000)
        tpm_limit, rpm_limit = self.get_effective_limits(spec)
        rpd_limit = int(spec.rpd_limit) if spec.rpd_limit else 0
        tpd_limit = int(spec.tpd_limit) if spec.tpd_limit else 0
        max_global = max(1, int(settings.LLM_MAX_CONCURRENT_REQUESTS))
        max_prov = max(1, int(settings.LLM_PROVIDER_MAX_CONCURRENT_REQUESTS))
        max_model = max(1, int(spec.max_concurrency))

        if not settings.LLM_RATE_LIMIT_ENABLED:
            return (
                RateLimitReservation(
                    reservation_id=req_id,
                    provider=spec.provider,
                    model=spec.model_id,
                    quota_scope=spec.quota_scope,
                    estimated_tokens=est,
                    tpm_limit=tpm_limit,
                    rpm_limit=rpm_limit,
                    tpd_limit=spec.tpd_limit,
                    rpd_limit=spec.rpd_limit,
                    used_tpm_after_reserve=est,
                    used_rpm_after_reserve=1,
                    wait_seconds=0.0,
                    backend="disabled",
                    day_bucket=day_bucket,
                ),
                "ok",
                0.0,
            )

        if self._use_redis():
            client = None
            try:
                client = self._redis_factory()
                try_script, _, _ = self._get_lua_scripts(client)
                keys = self._keys_for(spec, day_bucket)
                raw_res = try_script(
                    keys=keys,
                    args=[
                        int(now * 1000),
                        60000,
                        req_id,
                        est,
                        rpm_limit,
                        tpm_limit,
                        rpd_limit,
                        tpd_limit,
                        max_global,
                        max_prov,
                        max_model,
                        lease_ms,
                    ],
                )
                allowed = int(raw_res[0]) == 1
                reason = str(raw_res[1])
                wait_ms = float(raw_res[2])
                used_tpm = int(raw_res[3])
                used_rpm = int(raw_res[4])
                if allowed:
                    return (
                        RateLimitReservation(
                            reservation_id=req_id,
                            provider=spec.provider,
                            model=spec.model_id,
                            quota_scope=spec.quota_scope,
                            estimated_tokens=est,
                            tpm_limit=tpm_limit,
                            rpm_limit=rpm_limit,
                            tpd_limit=spec.tpd_limit,
                            rpd_limit=spec.rpd_limit,
                            used_tpm_after_reserve=used_tpm,
                            used_rpm_after_reserve=used_rpm,
                            wait_seconds=0.0,
                            backend="redis",
                            day_bucket=day_bucket,
                        ),
                        "ok",
                        0.0,
                    )
                return None, reason, max(0.0, wait_ms / 1000.0)
            except (RedisError, RuntimeError, ValueError, TypeError) as exc:
                # Safe conservative fallback: tighten local per-process TPM/concurrency share so workers don't stampede.
                logger.warning(
                    "Redis rate limiter unavailable (%s); applying conservative local fallback limiter.",
                    exc,
                )
                worker_share = max(1, int(settings.CELERY_WORKER_CONCURRENCY))
                safe_tpm = max(500, tpm_limit // worker_share)
                safe_rpm = max(1, rpm_limit // worker_share)
                return self._try_acquire_memory(
                    spec=spec,
                    req_id=req_id,
                    est=est,
                    now=now,
                    day_bucket=day_bucket,
                    tpm_limit=safe_tpm,
                    rpm_limit=safe_rpm,
                    rpd_limit=rpd_limit,
                    tpd_limit=tpd_limit,
                    max_global=max(1, max_global // worker_share),
                    max_prov=max(1, max_prov // worker_share),
                    max_model=max(1, max_model // worker_share),
                    lease_seconds=lease_ms / 1000.0,
                    backend_name="memory_fallback",
                )
            finally:
                if client is not None:
                    client.close()

        return self._try_acquire_memory(
            spec=spec,
            req_id=req_id,
            est=est,
            now=now,
            day_bucket=day_bucket,
            tpm_limit=tpm_limit,
            rpm_limit=rpm_limit,
            rpd_limit=rpd_limit,
            tpd_limit=tpd_limit,
            max_global=max_global,
            max_prov=max_prov,
            max_model=max_model,
            lease_seconds=lease_ms / 1000.0,
            backend_name="memory",
        )

    def acquire(
        self,
        spec: ModelSpec,
        estimated_tokens: int,
        *,
        max_wait_seconds: float | None = None,
        deadline: float | None = None,
    ) -> RateLimitReservation:
        """Wait (up to max_wait_seconds/deadline) until capacity is reserved, or raise LLMQuotaWaitTimeoutError."""
        wait_cap = (
            max(0.0, float(settings.LLM_MAX_WAIT_SECONDS))
            if max_wait_seconds is None
            else max(0.0, float(max_wait_seconds))
        )
        started = self._monotonic()
        effective_deadline = started + wait_cap
        if deadline is not None:
            effective_deadline = min(effective_deadline, deadline)

        last_wait_reason = "unknown"
        queue_wait_total = 0.0
        rate_limit_wait_total = 0.0
        while True:
            reservation, reason, recommended_wait = self.try_acquire(spec, estimated_tokens)
            if reservation is not None:
                reservation.queue_wait_seconds = queue_wait_total
                reservation.wait_seconds = rate_limit_wait_total
                if queue_wait_total > 0:
                    metrics_registry.record_llm_queue_wait(
                        provider=spec.provider,
                        model=spec.model_id,
                        wait_seconds=queue_wait_total,
                        reason=last_wait_reason if last_wait_reason.startswith("concurrency_") else "concurrency_global",
                    )
                if rate_limit_wait_total > 0:
                    metrics_registry.record_llm_rate_limit_wait(
                        provider=spec.provider,
                        model=spec.model_id,
                        wait_seconds=rate_limit_wait_total,
                        reason=last_wait_reason if not last_wait_reason.startswith("concurrency_") else "tpm",
                    )
                return reservation

            last_wait_reason = reason
            if reason in {"daily_exhausted", "request_exceeds_tpm"}:
                raise LLMQuotaWaitTimeoutError(
                    f"{spec.provider}/{spec.model_id} cannot serve request ({reason}).",
                    provider=spec.provider,
                    model=spec.model_id,
                )

            now = self._monotonic()
            remaining_wait = effective_deadline - now
            deterministic_exceeded = (
                recommended_wait > remaining_wait
                and (
                    reason in {"cooldown", "rpm"}
                    or (reason == "tpm" and not self._has_active_model_leases(spec))
                )
            )
            if remaining_wait <= 0 or deterministic_exceeded:
                waited = max(0.0, now - started)
                if reason.startswith("concurrency_"):
                    metrics_registry.record_llm_concurrency_timeout(
                        provider=spec.provider,
                        model=spec.model_id,
                        reason=reason,
                    )
                    raise LLMConcurrencyTimeoutError(
                        f"Timed out waiting {waited:.2f}s for {spec.provider}/{spec.model_id} capacity ({reason}).",
                        provider=spec.provider,
                        model=spec.model_id,
                    )
                raise LLMQuotaWaitTimeoutError(
                    f"Quota wait {recommended_wait:.2f}s exceeds cap for {spec.provider}/{spec.model_id} ({reason})."
                    if deterministic_exceeded
                    else f"Timed out waiting {waited:.2f}s for {spec.provider}/{spec.model_id} capacity ({reason}).",
                    provider=spec.provider,
                    model=spec.model_id,
                )

            # Bounded jittered sleep to avoid thundering herd across workers.
            jitter = random.uniform(0.02, 0.15)
            sleep_for = min(remaining_wait, max(0.05, recommended_wait) + jitter, 5.0)
            step_start = self._monotonic()
            self._sleep(sleep_for)
            elapsed_step = max(0.0, self._monotonic() - step_start) or sleep_for
            if reason.startswith("concurrency_"):
                queue_wait_total += elapsed_step
            else:
                rate_limit_wait_total += elapsed_step

    def reconcile(
        self,
        reservation: RateLimitReservation,
        *,
        actual_tokens: int | None = None,
        refund: bool = False,
    ) -> None:
        """Reconcile estimated reserved tokens with actual usage or refund on pre-send failure."""
        if reservation.reconciled:
            return
        reservation.reconciled = True
        if reservation.backend == "disabled":
            return

        actual = max(0, int(actual_tokens or 0))
        if reservation.backend == "redis":
            client = None
            try:
                client = self._redis_factory()
                _, reconcile_script, _ = self._get_lua_scripts(client)
                scope = reservation.quota_scope
                keys = [
                    f"codesentinel:llm:rpm:{reservation.provider}:{scope}",
                    f"codesentinel:llm:tpm_ts:{reservation.provider}:{scope}",
                    f"codesentinel:llm:tpm_vals:{reservation.provider}:{scope}",
                    f"codesentinel:llm:tpd:{reservation.provider}:{scope}:{reservation.day_bucket}",
                    f"codesentinel:llm:rpd:{reservation.provider}:{scope}:{reservation.day_bucket}",
                ]
                reconcile_script(
                    keys=keys,
                    args=[
                        reservation.reservation_id,
                        actual,
                        1 if refund else 0,
                        1 if reservation.tpd_limit else 0,
                        1 if reservation.rpd_limit else 0,
                    ],
                )
                return
            except (RedisError, RuntimeError, ValueError) as exc:
                logger.debug("Redis reconcile failed for %s: %s", reservation.reservation_id, exc)
            finally:
                if client is not None:
                    client.close()

        scope_key = f"{reservation.provider}:{reservation.quota_scope}"
        daily_key = f"{scope_key}:{reservation.day_bucket}"
        with self._lock:
            if refund:
                if scope_key in self._mem_rpm:
                    self._mem_rpm[scope_key] = deque(
                        item for item in self._mem_rpm[scope_key] if item[1] != reservation.reservation_id
                    )
                if scope_key in self._mem_tpm:
                    self._mem_tpm[scope_key] = deque(
                        item for item in self._mem_tpm[scope_key] if item[1] != reservation.reservation_id
                    )
                if reservation.rpd_limit and self._mem_daily_rpd.get(daily_key, 0) > 0:
                    self._mem_daily_rpd[daily_key] -= 1
                if reservation.tpd_limit and self._mem_daily_tpd.get(daily_key, 0) > 0:
                    self._mem_daily_tpd[daily_key] = max(
                        0, self._mem_daily_tpd[daily_key] - reservation.estimated_tokens
                    )
            elif scope_key in self._mem_tpm:
                updated: deque[tuple[float, str, int]] = deque()
                for ts, rid, tok in self._mem_tpm[scope_key]:
                    if rid == reservation.reservation_id:
                        updated.append((ts, rid, actual))
                    else:
                        updated.append((ts, rid, tok))
                self._mem_tpm[scope_key] = updated
                if reservation.tpd_limit:
                    delta = actual - reservation.estimated_tokens
                    self._mem_daily_tpd[daily_key] = max(
                        0, self._mem_daily_tpd.get(daily_key, 0) + delta
                    )

    def release(self, reservation: RateLimitReservation) -> None:
        """Release distributed concurrency leases held by a reservation."""
        if reservation.released:
            return
        reservation.released = True
        if reservation.backend == "disabled":
            return

        if reservation.backend == "redis":
            client = None
            try:
                client = self._redis_factory()
                _, _, release_script = self._get_lua_scripts(client)
                keys = [
                    "codesentinel:llm:conc:global",
                    f"codesentinel:llm:conc:prov:{reservation.provider}",
                    f"codesentinel:llm:conc:model:{reservation.provider}:{reservation.model}",
                ]
                release_script(keys=keys, args=[reservation.reservation_id])
                return
            except (RedisError, RuntimeError, ValueError) as exc:
                logger.debug("Redis lease release failed for %s: %s", reservation.reservation_id, exc)
            finally:
                if client is not None:
                    client.close()

        with self._lock:
            self._mem_leases_global.pop(reservation.reservation_id, None)
            prov_leases = self._mem_leases_prov.get(reservation.provider)
            if prov_leases:
                prov_leases.pop(reservation.reservation_id, None)
            model_key = f"{reservation.provider}:{reservation.model}"
            model_leases = self._mem_leases_model.get(model_key)
            if model_leases:
                model_leases.pop(reservation.reservation_id, None)

    @contextlib.contextmanager
    def reserve(
        self,
        spec: ModelSpec,
        estimated_tokens: int,
        *,
        max_wait_seconds: float | None = None,
        deadline: float | None = None,
    ):
        """Context manager that reserves capacity & concurrency and guarantees lease cleanup."""
        reservation = self.acquire(
            spec,
            estimated_tokens,
            max_wait_seconds=max_wait_seconds,
            deadline=deadline,
        )
        try:
            yield reservation
        finally:
            self.release(reservation)

    def _prune_memory_locked(self, scope_key: str, now: float) -> None:
        cutoff = now - 60.0
        rpm_q = self._mem_rpm.get(scope_key)
        if rpm_q:
            while rpm_q and rpm_q[0][0] <= cutoff:
                rpm_q.popleft()
        tpm_q = self._mem_tpm.get(scope_key)
        if tpm_q:
            while tpm_q and tpm_q[0][0] <= cutoff:
                tpm_q.popleft()

        for lease_map in (self._mem_leases_global,):
            expired_ids = [rid for rid, exp in lease_map.items() if exp <= now]
            for rid in expired_ids:
                lease_map.pop(rid, None)

        for nested in (self._mem_leases_prov, self._mem_leases_model):
            for map_ref in nested.values():
                expired_ids = [rid for rid, exp in map_ref.items() if exp <= now]
                for rid in expired_ids:
                    map_ref.pop(rid, None)

    def _try_acquire_memory(
        self,
        *,
        spec: ModelSpec,
        req_id: str,
        est: int,
        now: float,
        day_bucket: str,
        tpm_limit: int,
        rpm_limit: int,
        rpd_limit: int,
        tpd_limit: int,
        max_global: int,
        max_prov: int,
        max_model: int,
        lease_seconds: float,
        backend_name: str,
    ) -> tuple[RateLimitReservation | None, str, float]:
        scope_key = f"{spec.provider}:{spec.quota_scope}"
        daily_key = f"{scope_key}:{day_bucket}"
        model_key = f"{spec.provider}:{spec.model_id}"

        with self._lock:
            cd_until = self._mem_cooldowns.get(scope_key, 0.0)
            if cd_until > now:
                return None, "cooldown", cd_until - now

            self._prune_memory_locked(scope_key, now)

            if len(self._mem_leases_global) >= max_global:
                return None, "concurrency_global", 0.25
            prov_leases = self._mem_leases_prov.setdefault(spec.provider, {})
            if len(prov_leases) >= max_prov:
                return None, "concurrency_provider", 0.25
            model_leases = self._mem_leases_model.setdefault(model_key, {})
            if len(model_leases) >= max_model:
                return None, "concurrency_model", 0.25

            if rpd_limit > 0 and self._mem_daily_rpd.get(daily_key, 0) + 1 > rpd_limit:
                return None, "daily_exhausted", 0.0
            if tpd_limit > 0 and self._mem_daily_tpd.get(daily_key, 0) + est > tpd_limit:
                return None, "daily_exhausted", 0.0

            rpm_q = self._mem_rpm.setdefault(scope_key, deque())
            tpm_q = self._mem_tpm.setdefault(scope_key, deque())
            used_rpm = len(rpm_q)
            used_tpm = sum(tok for _, _, tok in tpm_q)

            if rpm_limit > 0 and used_rpm + 1 > rpm_limit:
                oldest_ts = rpm_q[0][0]
                return None, "rpm", max(0.1, (oldest_ts + 60.0) - now)

            if tpm_limit > 0 and used_tpm + est > tpm_limit:
                if used_tpm == 0 and est > tpm_limit:
                    return None, "request_exceeds_tpm", 0.0
                needed = (used_tpm + est) - tpm_limit
                freed = 0
                wait_s = 0.5
                for ts, _rid, tok in tpm_q:
                    freed += tok
                    if freed >= needed:
                        wait_s = max(0.1, (ts + 60.0) - now)
                        break
                return None, "tpm", wait_s

            rpm_q.append((now, req_id))
            tpm_q.append((now, req_id, est))
            if rpd_limit > 0:
                self._mem_daily_rpd[daily_key] = self._mem_daily_rpd.get(daily_key, 0) + 1
            if tpd_limit > 0:
                self._mem_daily_tpd[daily_key] = self._mem_daily_tpd.get(daily_key, 0) + est

            exp = now + lease_seconds
            self._mem_leases_global[req_id] = exp
            prov_leases[req_id] = exp
            model_leases[req_id] = exp

            return (
                RateLimitReservation(
                    reservation_id=req_id,
                    provider=spec.provider,
                    model=spec.model_id,
                    quota_scope=spec.quota_scope,
                    estimated_tokens=est,
                    tpm_limit=tpm_limit,
                    rpm_limit=rpm_limit,
                    tpd_limit=spec.tpd_limit,
                    rpd_limit=spec.rpd_limit,
                    used_tpm_after_reserve=used_tpm + est,
                    used_rpm_after_reserve=used_rpm + 1,
                    wait_seconds=0.0,
                    backend=backend_name,
                    day_bucket=day_bucket,
                ),
                "ok",
                0.0,
            )


distributed_llm_rate_limiter = DistributedLLMRateLimiter()
