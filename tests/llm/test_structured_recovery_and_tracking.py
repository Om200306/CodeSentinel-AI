from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda

from app.agents.nodes import specialized_agents
from app.config import settings
from app.core.metrics import metrics_registry
from app.schemas.agent import AIReviewResult
from app.schemas.multi_agent import SpecializedLLMAgentResponse
from app.services.llm.circuit_breaker import LLMCircuitBreaker
from app.services.llm.exceptions import LLMInvalidJSONError, LLMParsingError
from app.services.llm.manager import LLMManager
from app.services.llm.providers.base import invoke_langchain_structured_once
from app.services.llm.providers.groq import GroqProvider
from app.services.llm.rate_limiter import DistributedLLMRateLimiter
from app.services.llm.retry_handler import RetryHandler
from app.services.llm.router import ModelRouter
from app.services.llm.structured_output import (
    extract_failed_generation_text,
    parse_and_validate_json,
)
from app.services.llm.token_tracker import TokenTracker, track_llm_usage_scope


class _JsonValidateFailedError(Exception):
    def __init__(self, failed_generation: str, *, use_response_json: bool = False):
        self.status_code = 400
        if use_response_json:
            self.body = None
            self.response = SimpleNamespace(
                status_code=400,
                json=lambda: {
                    "error": {
                        "code": "json_validate_failed",
                        "message": "Failed to validate JSON",
                        "failed_generation": failed_generation,
                    }
                },
            )
            super().__init__("Error code: 400 - json_validate_failed")
        else:
            self.body = {
                "error": {
                    "code": "json_validate_failed",
                    "message": "Failed to validate JSON",
                    "failed_generation": failed_generation,
                }
            }
            super().__init__(f"Error code: 400 - {self.body}")


def test_repair_missing_optimization_suggestions_and_preserve_valid_findings():
    # Missing optimization_suggestions & observations in PerformanceAgent output
    partial_payload = json.dumps({
        "findings": [
            {
                "category": "performance",
                "severity": "medium",
                "confidence": 0.88,
                "title": "N+1 query in loop",
                "description": "Queries database per item.",
                "file_path": "app/service.py",
                "line": 12,
                "evidence": "db.query(User).get(uid)",
                "recommendation": "Use a single bulk IN query.",
            }
        ]
    })
    parsed, warnings = parse_and_validate_json(partial_payload, SpecializedLLMAgentResponse)
    assert len(parsed.findings) == 1
    assert parsed.findings[0].title == "N+1 query in loop"
    assert parsed.optimization_suggestions == []
    assert parsed.observations == []
    assert any("optimization_suggestions" in w for w in warnings)
    assert any("observations" in w for w in warnings)

    # AIReviewResult missing optimization_suggestions -> safely defaulted while keeping summary/findings
    ai_partial = json.dumps({
        "summary": "Reviewed auth.py",
        "findings": [],
        "overall_risk": "low",
    })
    ai_parsed, ai_warnings = parse_and_validate_json(ai_partial, AIReviewResult)
    assert ai_parsed.optimization_suggestions == []
    assert any("optimization_suggestions" in w for w in ai_warnings)

    # Completely wrong shape / missing non-collection required keys -> still raises LLMParsingError
    with pytest.raises(LLMParsingError):
        parse_and_validate_json(json.dumps({"unexpected": 1}), SpecializedLLMAgentResponse)
    with pytest.raises(LLMParsingError):
        parse_and_validate_json(json.dumps({"findings": []}), AIReviewResult)

    # Mixed valid + invalid finding preserves valid finding and drops invalid item without fabricating
    mixed_payload = json.dumps({
        "findings": [
            {
                "category": "performance",
                "severity": "high",
                "confidence": 0.9,
                "title": "Blocking sleep",
                "description": "Blocks event loop.",
                "file_path": "app/api.py",
                "line": 8,
                "evidence": "time.sleep(1)",
                "recommendation": "Use asyncio.sleep.",
            },
            {"category": "performance", "title": "Incomplete item missing required fields"},
        ],
        "observations": ["Checked async handlers"],
    })
    mixed_parsed, mixed_warnings = parse_and_validate_json(mixed_payload, SpecializedLLMAgentResponse)
    assert len(mixed_parsed.findings) == 1
    assert mixed_parsed.findings[0].title == "Blocking sleep"
    assert any("Dropped invalid finding #2" in w for w in mixed_warnings)


def test_extract_failed_generation_handles_response_json_and_escaped_quotes():
    raw_fg = json.dumps({
        "findings": [
            {
                "category": "performance",
                "severity": "medium",
                "confidence": 0.8,
                "title": 'Use "bulk_insert" helper',
                "description": "Avoid per-row insert.",
                "file_path": "app/dao.py",
                "line": 5,
                "evidence": 'session.add("row")',
                "recommendation": "Batch inserts.",
            }
        ],
        "observations": [],
    })
    exc = _JsonValidateFailedError(raw_fg, use_response_json=True)
    extracted = extract_failed_generation_text(exc)
    assert extracted == raw_fg


def test_json_validate_failed_repair_and_json_mode_retry_count_tracking(monkeypatch):
    metrics_registry.reset()
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_1234567890")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)
    monkeypatch.setattr(
        "app.core.metrics.get_redis_client",
        lambda: (_ for _ in ()).throw(RuntimeError("no redis")),
    )

    # 1. Recoverable failed_generation missing optimization_suggestions -> repaired in 1 call (repair_attempts=1)
    class _RecoverableGroq(GroqProvider):
        def build_chat_model(self, model_id, **_kw):
            class _FakeChat:
                def with_structured_output(self, *_a, **_k):
                    def _fail(_in):
                        raise _JsonValidateFailedError(
                            json.dumps({
                                "findings": [],
                                "observations": ["No bottlenecks found."],
                            })
                        )
                    return RunnableLambda(_fail)

                def invoke(self, _msgs):
                    raise AssertionError("Should not need json_mode call when failed_generation is repairable")
            return _FakeChat()

    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    groq1 = _RecoverableGroq()
    mgr1 = LLMManager(
        router=ModelRouter(providers={"groq": groq1}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=lambda _s: None),
        tracker=TokenTracker(),
    )

    res1 = mgr1.invoke_structured(
        specialized_agents._SPECIALIST_HUMAN_TEMPLATE,
        {
            "system_prompt": specialized_agents._LLM_SPECIALIST_PROMPTS["PerformanceAgent"],
            "architecture_summary": "FastAPI",
            "rag_context": "None",
            "signals": "None",
            "code_context": "def ok(): return 1",
        },
        SpecializedLLMAgentResponse,
        agent_name="PerformanceAgent",
    )
    assert res1.parsed.optimization_suggestions == []
    assert res1.metadata.repair_attempts == 1
    assert res1.metadata.structured_output_failures == 1
    assert res1.metadata.retry_count == 0

    # 2. Unrepairable failed_generation triggers json_mode 2nd API call -> retry_count MUST be 1!
    class _JsonModeRecoveryGroq(GroqProvider):
        def build_chat_model(self, model_id, **_kw):
            class _FakeChat:
                def with_structured_output(self, *_a, **_k):
                    return RunnableLambda(
                        lambda _in: (_ for _ in ()).throw(
                            _JsonValidateFailedError("not valid json {{{")
                        )
                    )

                def bind(self, **_kw):
                    return self

                def invoke(self, _msgs):
                    return AIMessage(
                        content=json.dumps({
                            "findings": [],
                            "optimization_suggestions": [],
                            "observations": ["Recovered via json_mode"],
                        }),
                        response_metadata={"finish_reason": "stop"},
                        usage_metadata={"input_tokens": 90, "output_tokens": 25, "total_tokens": 115},
                    )
            return _FakeChat()

    groq2 = _JsonModeRecoveryGroq()
    mgr2 = LLMManager(
        router=ModelRouter(providers={"groq": groq2}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=lambda _s: None),
        tracker=TokenTracker(),
    )
    res2 = mgr2.invoke_structured(
        ChatPromptTemplate.from_messages([("human", "{q}")]),
        {"q": "check"},
        SpecializedLLMAgentResponse,
        agent_name="PerformanceAgent",
    )
    assert res2.parsed.observations == ["Recovered via json_mode"]
    assert res2.metadata.structured_output_failures == 1
    assert res2.metadata.retry_count == 1
    assert res2.metadata.total_tokens == 115

    prom = metrics_registry.render_prometheus()
    assert "codesentinel_llm_structured_output_failures_total{" in prom
    assert 'codesentinel_llm_json_repairs_total{model="openai/gpt-oss-20b",outcome="succeeded",provider="groq"} 1' in prom
    metrics_registry.reset()


def test_saturated_model_routes_immediately_without_58s_wait_and_tracks_429_retries(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_FALLBACK_WAIT_THRESHOLD_SECONDS", 2.0)
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_1234567890")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)

    calls: list[str] = []

    class _MultiModelGroq(GroqProvider):
        def invoke_structured(self, model_id, prompt, prompt_inputs, schema, **kwargs):
            calls.append(model_id)
            if model_id == "llama-3.3-70b-versatile" and calls.count("llama-3.3-70b-versatile") == 1:
                exc = Exception("429 rate_limit_exceeded")
                exc.status_code = 429
                raise exc
            return (
                schema(findings=[], optimization_suggestions=[], observations=[f"ok:{model_id}"]),
                [],
                {"input_tokens": 110, "output_tokens": 30, "total_tokens": 140},
            )

    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    groq = _MultiModelGroq()

    # Saturate openai/gpt-oss-20b (PerformanceAgent's primary) so headroom < prompt tokens
    spec_20b = groq.get_model_spec("openai/gpt-oss-20b")
    res = rl.acquire(spec_20b, 6500)
    rl.release(res)

    sleeps: list[float] = []
    mgr = LLMManager(
        router=ModelRouter(providers={"groq": groq}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=sleeps.append, jitter_fn=lambda lo, _hi: lo),
        tracker=TokenTracker(),
    )

    with track_llm_usage_scope() as acc:
        out = mgr.invoke_structured(
            ChatPromptTemplate.from_messages([("human", "{code}")]),
            {"code": "x = 1\n" * 400},
            SpecializedLLMAgentResponse,
            agent_name="PerformanceAgent",
        )

    # Routed directly to unsaturated llama-3.3-70b-versatile (0s wait on 20b), hit 1x 429, retried, succeeded!
    assert out.metadata.model == "llama-3.3-70b-versatile"
    assert out.metadata.fallback_used is True
    assert out.metadata.retry_count == 1
    assert out.metadata.rate_limit_wait_seconds < 2.0
    assert out.metadata.provider_duration_ms >= 0.0
    assert "openai/gpt-oss-20b" not in calls

    snap = acc.snapshot()
    assert snap["retry_count"] == 1
    assert snap["fallback_count"] == 1
    assert snap["total_tokens"] == 140


def test_specialist_prompt_explicitly_requires_all_collection_fields():
    formatted = specialized_agents._SPECIALIST_HUMAN_TEMPLATE.format_messages(
        system_prompt=specialized_agents._LLM_SPECIALIST_PROMPTS["PerformanceAgent"],
        architecture_summary="FastAPI",
        rag_context="None",
        signals="None",
        code_context="def f(): pass",
    )
    text = "\n".join(str(m.content) for m in formatted)
    assert "findings" in text
    assert "optimization_suggestions" in text
    assert "observations" in text
    assert "[]" in text


def test_invoke_langchain_structured_once_propagates_unrecoverable_schema_error():
    class _AlwaysInvalidChat:
        def with_structured_output(self, *_a, **_k):
            return RunnableLambda(lambda _in: (_ for _ in ()).throw(_JsonValidateFailedError("bad{{{")))

        def bind(self, **_kw):
            return self

        def invoke(self, _msgs):
            return AIMessage(content="not json at all", response_metadata={"finish_reason": "stop"})

    diag: dict[str, int] = {}
    with pytest.raises(LLMInvalidJSONError):
        invoke_langchain_structured_once(
            _AlwaysInvalidChat(),
            ChatPromptTemplate.from_messages([("human", "{q}")]),
            {"q": "hi"},
            SpecializedLLMAgentResponse,
            operation_name="unrecoverable-test",
            use_strict_schema=True,
            supports_json_mode=True,
            provider_name="groq",
            model_name="openai/gpt-oss-20b",
            diagnostics_out=diag,
        )
    assert diag["structured_output_failures"] == 2
    assert diag["json_mode_fallback_attempts"] == 1
