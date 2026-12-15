from __future__ import annotations

import json
import logging

from app.core.logging import log_context
from app.core.metrics import metrics_registry
from app.services.llm.providers.base import ModelSpec
from app.services.llm.token_tracker import TokenTracker, track_llm_usage_scope


def test_token_tracker_logs_structured_event_and_updates_metrics(caplog, monkeypatch):
    metrics_registry.reset()
    monkeypatch.setattr(
        "app.core.metrics.get_redis_client",
        lambda: (_ for _ in ()).throw(RuntimeError("no redis")),
    )

    tracker = TokenTracker()
    spec = ModelSpec(
        provider="groq",
        model_id="openai/gpt-oss-120b",
        cost_per_1k_input_usd=0.00015,
        cost_per_1k_output_usd=0.00075,
    )

    with (
        caplog.at_level(logging.INFO),
        log_context(job_id="job-xyz", user_id=42, review_id=7),
        track_llm_usage_scope() as acc,
    ):
                rec = tracker.record(
                    agent="SecurityAgent",
                    provider="groq",
                    model="openai/gpt-oss-120b",
                    spec=spec,
                    estimated_input_tokens=2900,
                    usage={"input_tokens": 2800, "output_tokens": 900, "total_tokens": 3700},
                    remaining_budget=3300,
                    rate_limit_wait_seconds=1.25,
                    retry_count=1,
                    fallback_used=False,
                    fallback_from=None,
                    duration_ms=3200.5,
                    status="success",
                )

    snap = acc.snapshot()
    assert snap["calls"] == 1
    assert snap["input_tokens"] == 2800
    assert snap["output_tokens"] == 900
    assert snap["total_tokens"] == 3700
    assert snap["retry_count"] == 1
    assert snap["rate_limit_wait_seconds"] == 1.25
    assert rec.job_id == "job-xyz"
    assert rec.user_id == 42

    payloads = [
        json.loads(r.message)
        for r in caplog.records
        if r.message.startswith("{") and "llm_request_completed" in r.message
    ]
    assert len(payloads) == 1
    assert payloads[0]["event"] == "llm_request_completed"
    assert payloads[0]["agent"] == "SecurityAgent"
    assert payloads[0]["provider"] == "groq"
    assert payloads[0]["model"] == "openai/gpt-oss-120b"
    assert payloads[0]["remaining_budget"] == 3300

    prom = metrics_registry.render_prometheus()
    assert 'codesentinel_llm_requests_total{model="openai/gpt-oss-120b",provider="groq",status="ok"} 1' in prom
    assert 'codesentinel_llm_tokens_total{model="openai/gpt-oss-120b",provider="groq",token_type="total"} 3700' in prom
    metrics_registry.reset()
