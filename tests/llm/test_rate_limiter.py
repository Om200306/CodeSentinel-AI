from __future__ import annotations

import threading
import time

import pytest
from redis.exceptions import RedisError

from app.config import settings
from app.services.llm.exceptions import LLMQuotaWaitTimeoutError
from app.services.llm.providers.base import ModelSpec
from app.services.llm.rate_limiter import DistributedLLMRateLimiter


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _MockRedisState:
    """In-memory shared state simulating Redis Lua execution across multiple worker instances."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rpm: dict[str, dict[str, float]] = {}
        self.tpm_ts: dict[str, dict[str, float]] = {}
        self.tpm_val: dict[str, dict[str, int]] = {}
        self.cooldowns: dict[str, int] = {}
        self.counters: dict[str, int] = {}
        self.leases: dict[str, dict[str, float]] = {}

    def eval_try_acquire(self, keys: list[str], args: list[object]) -> list[object]:
        rpm_key, tpm_ts_key, tpm_val_key, cd_key, rpd_key, tpd_key, cg_key, cp_key, cm_key = keys
        now_ms = int(args[0])
        window_ms = int(args[1])
        req_id = str(args[2])
        est_tokens = int(args[3])
        rpm_limit = int(args[4])
        tpm_limit = int(args[5])
        rpd_limit = int(args[6])
        tpd_limit = int(args[7])
        max_global = int(args[8])
        max_prov = int(args[9])
        max_model = int(args[10])
        lease_ttl_ms = int(args[11])
        cutoff = now_ms - window_ms

        with self.lock:
            cd_until = self.cooldowns.get(cd_key, 0)
            if cd_until > now_ms:
                return [0, "cooldown", cd_until - now_ms, 0, 0]

            rpm_map = self.rpm.setdefault(rpm_key, {})
            for k in [k for k, ts in rpm_map.items() if ts <= cutoff]:
                rpm_map.pop(k, None)

            ts_map = self.tpm_ts.setdefault(tpm_ts_key, {})
            val_map = self.tpm_val.setdefault(tpm_val_key, {})
            for k in [k for k, ts in ts_map.items() if ts <= cutoff]:
                ts_map.pop(k, None)
                val_map.pop(k, None)

            for lkey in (cg_key, cp_key, cm_key):
                lmap = self.leases.setdefault(lkey, {})
                for lid in [lid for lid, exp in lmap.items() if exp <= now_ms]:
                    lmap.pop(lid, None)

            used_rpm = len(rpm_map)
            used_tpm = sum(val_map.values())

            if len(self.leases[cg_key]) >= max_global:
                return [0, "concurrency_global", 250, used_tpm, used_rpm]
            if len(self.leases[cp_key]) >= max_prov:
                return [0, "concurrency_provider", 250, used_tpm, used_rpm]
            if len(self.leases[cm_key]) >= max_model:
                return [0, "concurrency_model", 250, used_tpm, used_rpm]

            if rpd_limit > 0 and self.counters.get(rpd_key, 0) + 1 > rpd_limit:
                return [0, "daily_exhausted", 0, used_tpm, used_rpm]
            if tpd_limit > 0 and self.counters.get(tpd_key, 0) + est_tokens > tpd_limit:
                return [0, "daily_exhausted", 0, used_tpm, used_rpm]

            if rpm_limit > 0 and used_rpm + 1 > rpm_limit:
                oldest = min(rpm_map.values())
                return [0, "rpm", max(100, int((oldest + window_ms) - now_ms)), used_tpm, used_rpm]

            if tpm_limit > 0 and used_tpm + est_tokens > tpm_limit:
                if used_tpm == 0 and est_tokens > tpm_limit:
                    return [0, "request_exceeds_tpm", 0, used_tpm, used_rpm]
                needed = (used_tpm + est_tokens) - tpm_limit
                freed = 0
                wait_ms = 500
                for rid, ts in sorted(ts_map.items(), key=lambda kv: kv[1]):
                    freed += val_map.get(rid, 0)
                    if freed >= needed:
                        wait_ms = max(100, int((ts + window_ms) - now_ms))
                        break
                return [0, "tpm", wait_ms, used_tpm, used_rpm]

            rpm_map[req_id] = float(now_ms)
            ts_map[req_id] = float(now_ms)
            val_map[req_id] = est_tokens
            if rpd_limit > 0:
                self.counters[rpd_key] = self.counters.get(rpd_key, 0) + 1
            if tpd_limit > 0:
                self.counters[tpd_key] = self.counters.get(tpd_key, 0) + est_tokens

            exp = float(now_ms + lease_ttl_ms)
            self.leases[cg_key][req_id] = exp
            self.leases[cp_key][req_id] = exp
            self.leases[cm_key][req_id] = exp
            return [1, "ok", 0, used_tpm + est_tokens, used_rpm + 1]

    def eval_reconcile(self, keys: list[str], args: list[object]) -> int:
        rpm_key, tpm_ts_key, tpm_val_key, tpd_key, rpd_key = keys
        req_id = str(args[0])
        actual_tokens = int(args[1])
        refund = int(args[2])
        has_tpd = int(args[3])
        has_rpd = int(args[4])

        with self.lock:
            val_map = self.tpm_val.setdefault(tpm_val_key, {})
            prev = val_map.get(req_id)
            if refund == 1:
                self.rpm.get(rpm_key, {}).pop(req_id, None)
                self.tpm_ts.get(tpm_ts_key, {}).pop(req_id, None)
                val_map.pop(req_id, None)
                if has_rpd == 1 and self.counters.get(rpd_key, 0) > 0:
                    self.counters[rpd_key] -= 1
                if has_tpd == 1 and prev:
                    self.counters[tpd_key] = max(0, self.counters.get(tpd_key, 0) - prev)
                return 1
            if prev is not None:
                val_map[req_id] = actual_tokens
                if has_tpd == 1:
                    self.counters[tpd_key] = max(0, self.counters.get(tpd_key, 0) + (actual_tokens - prev))
            return 1

    def eval_release(self, keys: list[str], args: list[object]) -> int:
        req_id = str(args[0])
        with self.lock:
            for lkey in keys:
                self.leases.get(lkey, {}).pop(req_id, None)
        return 1


class _FakeRedisClient:
    def __init__(self, state: _MockRedisState) -> None:
        self._state = state

    def register_script(self, script: str):
        if "ZRANGEBYSCORE" in script:
            return lambda keys, args: self._state.eval_try_acquire(keys, args)
        if "HGET" in script:
            return lambda keys, args: self._state.eval_reconcile(keys, args)
        return lambda keys, args: self._state.eval_release(keys, args)

    def get(self, key: str):
        return self._state.cooldowns.get(key)

    def set(self, key: str, val: str, px: int | None = None):
        self._state.cooldowns[key] = int(val)

    def zremrangebyscore(self, *_args):
        return 0

    def zrangebyscore(self, *_args):
        return []

    def zcard(self, key: str):
        return len(self._state.rpm.get(key, {}))

    def hvals(self, key: str):
        return list(self._state.tpm_val.get(key, {}).values())

    def close(self) -> None:
        return None


def test_groq_conservative_tpm_and_rpm_enforcement_and_reconciliation(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "redis")
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 4)
    monkeypatch.setattr(settings, "LLM_PROVIDER_MAX_CONCURRENT_REQUESTS", 4)

    clock = _FakeClock()
    sleeps: list[float] = []

    def _sleep(sec: float) -> None:
        sleeps.append(sec)
        clock.advance(sec)

    shared_redis = _MockRedisState()
    limiter = DistributedLLMRateLimiter(
        redis_client_factory=lambda: _FakeRedisClient(shared_redis),
        clock_fn=clock,
        sleep_fn=_sleep,
    )

    spec = ModelSpec(
        provider="groq",
        model_id="openai/gpt-oss-20b",
        tpm_limit=8000,
        safety_ratio=0.875,  # 7,000 effective TPM
        rpm_limit=3,
        max_concurrency=4,
    )
    assert spec.effective_tpm_limit == 7000

    # Reserve 4000 tokens -> succeeds (remaining 3000)
    res1 = limiter.acquire(spec, 4000)
    assert res1.used_tpm_after_reserve == 4000
    assert res1.remaining_tpm_budget == 3000
    limiter.reconcile(res1, actual_tokens=3600)
    limiter.release(res1)

    # Second request for 3500 tokens exceeds 7000 (3600 + 3500 = 7100) -> waits until window slides
    res2 = limiter.acquire(spec, 3500, max_wait_seconds=70.0)
    assert sleeps, "Expected rate-limiter to wait for TPM sliding window"
    assert res2.wait_seconds >= 60.0
    limiter.release(res2)

    # RPM limit enforcement (rpm_limit=3) within a fresh window
    clock.advance(65.0)
    for _ in range(3):
        r = limiter.acquire(spec, 500)
        limiter.release(r)

    # 4th request in same minute hits RPM limit and times out when max_wait_seconds=1.0
    with pytest.raises(LLMQuotaWaitTimeoutError):
        limiter.acquire(spec, 500, max_wait_seconds=1.0)


def test_atomic_reservations_across_multiple_simulated_celery_workers(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "redis")
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 2)
    monkeypatch.setattr(settings, "LLM_PROVIDER_MAX_CONCURRENT_REQUESTS", 2)

    shared_redis = _MockRedisState()
    # Two separate DistributedLLMRateLimiter instances simulating two Celery worker processes
    worker_a = DistributedLLMRateLimiter(redis_client_factory=lambda: _FakeRedisClient(shared_redis))
    worker_b = DistributedLLMRateLimiter(redis_client_factory=lambda: _FakeRedisClient(shared_redis))

    spec = ModelSpec(
        provider="groq",
        model_id="openai/gpt-oss-20b",
        tpm_limit=8000,
        safety_ratio=0.875,  # 7000
        rpm_limit=30,
        max_concurrency=2,
    )

    granted: list[str] = []
    lock = threading.Lock()
    in_flight = {"cur": 0, "peak": 0}

    def _run(limiter: DistributedLLMRateLimiter, worker_tag: str) -> None:
        res, _reason, _ = limiter.try_acquire(spec, 3000)
        if res is None:
            return
        try:
            with lock:
                in_flight["cur"] += 1
                in_flight["peak"] = max(in_flight["peak"], in_flight["cur"])
                granted.append(worker_tag)
            time.sleep(0.03)
        finally:
            with lock:
                in_flight["cur"] -= 1
            limiter.release(res)

    threads = [
        threading.Thread(target=_run, args=(worker_a, "A1")),
        threading.Thread(target=_run, args=(worker_b, "B1")),
        threading.Thread(target=_run, args=(worker_a, "A2")),
        threading.Thread(target=_run, args=(worker_b, "B2")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # Only 2 x 3000 = 6000 <= 7000 TPM (and <= 2 max concurrency) could fit simultaneously!
    assert len(granted) == 2
    assert in_flight["peak"] <= 2


def test_refund_on_failed_pre_send_and_daily_quota_fast_fail(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "redis")

    shared_redis = _MockRedisState()
    limiter = DistributedLLMRateLimiter(redis_client_factory=lambda: _FakeRedisClient(shared_redis))
    spec = ModelSpec(
        provider="gemini",
        model_id="gemini-2.5-flash",
        tpm_limit=10000,
        rpm_limit=10,
        rpd_limit=1,
        max_concurrency=2,
    )

    res1 = limiter.acquire(spec, 1000)
    limiter.reconcile(res1, refund=True)
    limiter.release(res1)

    # Because res1 was refunded, rpd=1 is still available!
    res2 = limiter.acquire(spec, 1000)
    limiter.reconcile(res2, actual_tokens=900)
    limiter.release(res2)

    # Now rpd=1 is exhausted -> raises immediately without sleeping
    with pytest.raises(LLMQuotaWaitTimeoutError, match="daily_exhausted"):
        limiter.acquire(spec, 500, max_wait_seconds=30.0)


def test_redis_unavailability_uses_conservative_fallback(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "redis")
    monkeypatch.setattr(settings, "CELERY_WORKER_CONCURRENCY", 2)
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 2)
    monkeypatch.setattr(settings, "LLM_PROVIDER_MAX_CONCURRENT_REQUESTS", 2)

    def _broken_redis():
        raise RedisError("Connection refused")

    limiter = DistributedLLMRateLimiter(redis_client_factory=_broken_redis)
    spec = ModelSpec(
        provider="groq",
        model_id="openai/gpt-oss-20b",
        tpm_limit=8000,
        safety_ratio=0.875,  # 7000 -> divided by 2 workers => 3500 safe local TPM
        rpm_limit=30,
        max_concurrency=2,
    )

    # First 2000 fits under safe local share (3500)
    res, reason, _ = limiter.try_acquire(spec, 2000)
    assert res is not None
    assert res.backend == "memory_fallback"
    assert reason == "ok"
    limiter.release(res)

    # Second 2000 exceeds safe local share (2000 + 2000 > 3500) -> blocked safely, NOT uncontrolled!
    res2, reason2, _ = limiter.try_acquire(spec, 2000)
    assert res2 is None
    assert reason2 == "tpm"
