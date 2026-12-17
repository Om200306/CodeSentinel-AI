from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda

from app.agents.nodes import ai_reviewer, specialized_agents, test_generator
from app.config import settings
from app.core.metrics import metrics_registry
from app.schemas.agent import AIReviewResult, TestGenerationResult
from app.schemas.multi_agent import SpecializedLLMAgentResponse
from app.services.llm.circuit_breaker import LLMCircuitBreaker
from app.services.llm.exceptions import (
    LLMAllProvidersExhaustedError,
    LLMErrorCategory,
    LLMInvalidJSONError,
    LLMParsingError,
    LLMQuotaWaitTimeoutError,
    classify_llm_error,
)
from app.services.llm.manager import LLMManager
from app.services.llm.providers.base import ModelSpec, invoke_langchain_structured_once
from app.services.llm.providers.gemini import GeminiProvider
from app.services.llm.providers.groq import GroqProvider
from app.services.llm.rate_limiter import DistributedLLMRateLimiter
from app.services.llm.retry_handler import RetryHandler
from app.services.llm.router import ModelRouter
from app.services.llm.structured_output import (
    build_json_mode_messages,
    build_strict_json_schema,
    parse_and_validate_json,
)
from app.services.llm.token_tracker import TokenTracker, track_llm_usage_scope


class _GroqJsonValidateFailedError(Exception):
    def __init__(self, failed_generation: str | None = None, *, headers: dict[str, str] | None = None):
        self.status_code = 400
        self.body = {
            "error": {
                "code": "json_validate_failed",
                "message": "Failed to validate JSON. Please adjust your prompt.",
                "failed_generation": failed_generation,
            }
        }
        self.response = SimpleNamespace(status_code=400, headers=headers or {})
        super().__init__(f"Error code: 400 - {self.body}")


class _HttpError(Exception):
    def __init__(self, message: str, *, status_code: int, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.response = SimpleNamespace(status_code=status_code, headers=headers or {})


def test_all_agent_prompts_and_strict_schemas_are_consistent():
    # All 3 structured schemas must build valid Groq strict JSON schemas.
    for schema_cls in (SpecializedLLMAgentResponse, AIReviewResult, TestGenerationResult):
        strict = build_strict_json_schema(schema_cls)
        assert strict["additionalProperties"] is False
        assert set(strict["required"]) == set(strict["properties"].keys())

    # Specialist prompt explicitly instructs all required top-level and item fields.
    sp_msgs = specialized_agents._SPECIALIST_HUMAN_TEMPLATE.format_messages(
        system_prompt=specialized_agents._LLM_SPECIALIST_PROMPTS["PerformanceAgent"],
        architecture_summary="FastAPI",
        rag_context="None",
        signals="None",
        code_context="def f(): pass",
    )
    sp_text = "\n".join(str(m.content) for m in sp_msgs)
    for key in ("findings", "optimization_suggestions", "observations", "file_path", "recommendation", "explanation"):
        assert key in sp_text
    assert "[]" in sp_text

    # AIReviewer prompt explicitly instructs all required fields.
    ai_msgs = ai_reviewer._AI_REVIEW_PROMPT.format_messages(code_context="[]", static_findings="[]")
    ai_text = "\n".join(str(m.content) for m in ai_msgs)
    for key in ("summary", "findings", "optimization_suggestions", "overall_risk", "recommendation"):
        assert key in ai_text

    # TestGenerator prompt explicitly instructs generated_tests and item fields.
    tg_msgs = test_generator._TEST_GEN_PROMPT.format_messages(code_context="[]", ai_review="{}")
    tg_text = "\n".join(str(m.content) for m in tg_msgs)
    for key in ("generated_tests", "file_path", "framework", "test_name", "test_code"):
        assert key in tg_text

    # build_json_mode_messages merges schema hint into leading SystemMessage (not trailing).
    built = build_json_mode_messages(
        specialized_agents._SPECIALIST_HUMAN_TEMPLATE,
        {
            "system_prompt": "sys",
            "architecture_summary": "arch",
            "rag_context": "none",
            "signals": "none",
            "code_context": "x = 1",
        },
        SpecializedLLMAgentResponse,
    )
    assert isinstance(built[0], SystemMessage)
    assert "SpecializedLLMAgentResponse" in built[0].content
    assert all(not isinstance(m, SystemMessage) for m in built[1:])


def test_missing_required_fields_invalid_json_and_partial_preservation():
    # Missing optimization_suggestions on PerformanceAgent response + architecture category normalization.
    raw = json.dumps({
        "findings": [
            {
                "category": "architecture",
                "severity": "medium",
                "confidence": 0.75,
                "title": "High coupling",
                "description": "Module imports too many internals.",
                "file_path": "app/service.py",
                "line": 1,
                "evidence": "import a, b, c",
                "recommendation": "Extract facade.",
            }
        ],
        "observations": ["Reviewed module boundaries."],
    })
    parsed, warnings = parse_and_validate_json(raw, SpecializedLLMAgentResponse)
    assert parsed.optimization_suggestions == []
    assert parsed.findings[0].category == "quality"
    assert any("optimization_suggestions" in w for w in warnings)

    # AIReviewResult preserves valid findings when another finding is invalid.
    ai_mixed = json.dumps({
        "summary": "Reviewed files.",
        "findings": [
            {
                "category": "security",
                "severity": "high",
                "confidence": 0.9,
                "title": "SQL injection",
                "description": "Unsanitized query.",
                "file_path": "app/db.py",
                "line": 10,
                "evidence": "cur.execute(f'SELECT {x}')",
                "recommendation": "Parameterize query.",
            },
            {"category": "security", "title": "Broken item"},
        ],
        "overall_risk": "high",
    })
    ai_parsed, ai_warnings = parse_and_validate_json(ai_mixed, AIReviewResult)
    assert len(ai_parsed.findings) == 1
    assert ai_parsed.optimization_suggestions == []
    assert any("Dropped invalid finding #2" in w for w in ai_warnings)

    # Malformed prose-wrapped JSON with trailing comma repairs cleanly.
    messy = 'Result:\n```json\n{"findings": [], "observations": ["ok",],}\n```'
    messy_parsed, messy_warn = parse_and_validate_json(messy, SpecializedLLMAgentResponse)
    assert messy_parsed.optimization_suggestions == []
    assert messy_parsed.observations == ["ok"]
    assert messy_warn

    # Unrecoverable non-JSON and completely wrong schema still fail explicitly.
    with pytest.raises(LLMInvalidJSONError):
        parse_and_validate_json("plain text without json", SpecializedLLMAgentResponse)
    with pytest.raises(LLMParsingError):
        parse_and_validate_json(json.dumps({"wrong": True}), AIReviewResult)


def test_http_400_json_validate_failed_classification_and_json_mode_recovery(monkeypatch):
    # json_validate_failed is fallback-eligible RESPONSE_ERROR, whereas generic 400 is BAD_REQUEST.
    c_jvf = classify_llm_error(_GroqJsonValidateFailedError("{bad"), provider="groq", model="openai/gpt-oss-20b")
    assert c_jvf.category == LLMErrorCategory.RESPONSE_ERROR
    assert c_jvf.fallback_eligible is True
    assert c_jvf.retryable is False

    c_generic = classify_llm_error(_HttpError("invalid input", status_code=400), provider="groq", model="m")
    assert c_generic.category == LLMErrorCategory.BAD_REQUEST
    assert c_generic.fallback_eligible is False

    # include_raw parsing_error falls back to json_mode, and json_mode json_validate_failed recovers failed_generation.
    class _IncludeRawThenJsonModeChat:
        def __init__(self):
            self.calls = 0

        def with_structured_output(self, *_a, **_k):
            def _invoke(_in):
                self.calls += 1
                return {
                    "raw": AIMessage(
                        content="not json",
                        response_metadata={"finish_reason": "stop"},
                        usage_metadata={"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
                    ),
                    "parsed": None,
                    "parsing_error": ValueError("bad json"),
                }
            return RunnableLambda(_invoke)

        def bind(self, **_kw):
            return self

        def invoke(self, _msgs):
            self.calls += 1
            raise _GroqJsonValidateFailedError(
                json.dumps({
                    "findings": [],
                    "observations": ["Recovered from json_mode failed_generation"],
                })
            )

    diag: dict[str, int] = {}
    parsed, warnings, _usage = invoke_langchain_structured_once(
        _IncludeRawThenJsonModeChat(),
        ChatPromptTemplate.from_messages([("human", "{q}")]),
        {"q": "check"},
        SpecializedLLMAgentResponse,
        operation_name="include-raw-fallback",
        use_strict_schema=True,
        supports_json_mode=True,
        provider_name="groq",
        model_name="openai/gpt-oss-20b",
        diagnostics_out=diag,
    )
    assert parsed.observations == ["Recovered from json_mode failed_generation"]
    assert parsed.optimization_suggestions == []
    assert diag["structured_output_failures"] == 2
    assert diag["json_mode_fallback_attempts"] == 1
    assert diag["repair_attempts"] == 1
    assert any("optimization_suggestions" in w for w in warnings)


def test_http_429_58s_retry_after_escalates_immediately_and_accumulates_tokens_on_fallback(monkeypatch):
    metrics_registry.reset()
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_FALLBACK_PROVIDERS", "gemini")
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_FALLBACK_WAIT_THRESHOLD_SECONDS", 5.0)
    monkeypatch.setattr(settings, "LLM_RETRY_MAX_DELAY_SECONDS", 60.0)
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_1234567890")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIza_test_1234567890")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)
    monkeypatch.setattr(settings, "SECURITY_AGENT_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "PERFORMANCE_AGENT_MODEL", "openai/gpt-oss-20b")

    sleeps: list[float] = []

    class _Groq429ThenAltSuccess(GroqProvider):
        def __init__(self):
            super().__init__()
            self.calls: list[str] = []

        def invoke_structured(self, model_id, prompt, prompt_inputs, schema, **kwargs):
            self.calls.append(model_id)
            if model_id == "openai/gpt-oss-20b":
                raise _HttpError(
                    "Rate limit reached. Please try again in 58s",
                    status_code=429,
                    headers={"Retry-After": "58", "x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "58s"},
                )
            return (
                schema(findings=[], optimization_suggestions=[], observations=[f"ok:{model_id}"]),
                [],
                {"input_tokens": 100, "output_tokens": 25, "total_tokens": 125},
            )

    rl = DistributedLLMRateLimiter(sleep_fn=sleeps.append)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    groq = _Groq429ThenAltSuccess()
    mgr = LLMManager(
        router=ModelRouter(providers={"groq": groq}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=sleeps.append),
        tracker=TokenTracker(),
    )

    with track_llm_usage_scope() as acc:
        res = mgr.invoke_structured(
            ChatPromptTemplate.from_messages([("human", "{q}")]),
            {"q": "check"},
            SpecializedLLMAgentResponse,
            agent_name="PerformanceAgent",
        )

    # Must escalate immediately to alternative model without sleeping 58s!
    assert sleeps == []
    assert res.metadata.model != "openai/gpt-oss-20b"
    assert res.metadata.fallback_used is True
    assert res.metadata.fallback_attempts >= 1
    assert res.metadata.retry_count == 1
    assert rl.get_cooldown_remaining("groq", "openai/gpt-oss-20b") > 50.0
    # Independent quota model (e.g. llama-3.3-70b-versatile) has 0 cooldown.
    assert rl.get_cooldown_remaining("groq", res.metadata.model) == 0.0
    assert acc.snapshot()["fallback_attempts"] >= 1


def test_gemini_json_fallback_and_multi_attempt_token_cost_tracking(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", False)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIza_fake_key_1234567890123456")

    req_count = {"n": 0}

    def _transport(request: httpx.Request) -> httpx.Response:
        req_count["n"] += 1
        if req_count["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": "not valid json"}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 60, "candidatesTokenCount": 15, "totalTokenCount": 75},
                },
                headers={"x-ratelimit-remaining-requests": "5"},
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps({
                                        "findings": [],
                                        "observations": ["Gemini plain JSON fallback ok"],
                                    })
                                }
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 70, "candidatesTokenCount": 20, "totalTokenCount": 90},
            },
        )

    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    gem = GeminiProvider(http_transport=httpx.MockTransport(_transport))
    mgr = LLMManager(
        router=ModelRouter(providers={"gemini": gem}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=lambda _s: None),
        tracker=TokenTracker(),
    )

    res = mgr.invoke_structured(
        ChatPromptTemplate.from_messages([("human", "{q}")]),
        {"q": "check"},
        SpecializedLLMAgentResponse,
        agent_name="PerformanceAgent",
    )
    assert res.parsed.optimization_suggestions == []
    assert res.metadata.structured_output_failures == 1
    assert res.metadata.repair_attempts == 1
    assert res.metadata.retry_count == 1
    # Both attempt 1 (75 tokens) and attempt 2 (90 tokens) are recorded!
    assert res.metadata.input_tokens == 130
    assert res.metadata.output_tokens == 35
    assert res.metadata.total_tokens == 165
    assert res.metadata.estimated_cost_usd > 0.0


def test_retry_exhaustion_token_budget_and_concurrent_independent_models(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 1)
    monkeypatch.setattr(settings, "LLM_MAX_TOTAL_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 4)
    monkeypatch.setattr(settings, "LLM_PROVIDER_MAX_CONCURRENT_REQUESTS", 4)
    monkeypatch.setattr(settings, "LLM_MODEL_MAX_CONCURRENT_REQUESTS", 2)
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_1234567890")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)
    monkeypatch.setattr(settings, "SECURITY_AGENT_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "PERFORMANCE_AGENT_MODEL", "openai/gpt-oss-20b")

    # 1. Retry exhaustion records attempts & raises LLMAllProvidersExhaustedError.
    class _Always503Groq(GroqProvider):
        def invoke_structured(self, model_id, prompt, prompt_inputs, schema, **kwargs):
            raise _HttpError("503 unavailable", status_code=503)

    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    mgr = LLMManager(
        router=ModelRouter(providers={"groq": _Always503Groq()}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=lambda _s: None),
        tracker=TokenTracker(),
    )

    with (
        track_llm_usage_scope() as acc,
        pytest.raises(LLMAllProvidersExhaustedError) as exc_info,
    ):
        mgr.invoke_structured(
            ChatPromptTemplate.from_messages([("human", "{q}")]),
            {"q": "fail"},
            SpecializedLLMAgentResponse,
            agent_name="SecurityAgent",
        )
    assert len(exc_info.value.attempts) >= 1
    assert acc.snapshot()["retry_count"] >= 1

    # 2. Token budget enforcement: oversized request fails fast with request_exceeds_tpm.
    spec_small = ModelSpec(provider="groq", model_id="small", tpm_limit=1000, safety_ratio=1.0, rpm_limit=30)
    with pytest.raises(LLMQuotaWaitTimeoutError, match="request_exceeds_tpm"):
        rl.acquire(spec_small, 1500, max_wait_seconds=10.0)

    # 3. Concurrent requests across SecurityAgent (120b) and PerformanceAgent (20b) run in parallel without blocking!
    class _ParallelGroq(GroqProvider):
        def invoke_structured(self, model_id, prompt, prompt_inputs, schema, **kwargs):
            time.sleep(0.05)
            return (
                schema(findings=[], optimization_suggestions=[], observations=[model_id]),
                [],
                {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
            )

    rl2 = DistributedLLMRateLimiter()
    rl2.reset_memory()
    cb2 = LLMCircuitBreaker()
    cb2.reset_memory()
    mgr2 = LLMManager(
        router=ModelRouter(providers={"groq": _ParallelGroq()}, rate_limiter=rl2, circuit_breaker=cb2),
        rate_limiter=rl2,
        circuit_breaker=cb2,
        retry_handler=RetryHandler(),
        tracker=TokenTracker(),
    )

    outputs: list[str] = []
    errs: list[Exception] = []

    def _run(agent: str):
        try:
            r = mgr2.invoke_structured(
                ChatPromptTemplate.from_messages([("human", "{q}")]),
                {"q": agent},
                SpecializedLLMAgentResponse,
                agent_name=agent,
            )
            outputs.append(r.metadata.model)
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    threads = [
        threading.Thread(target=_run, args=("SecurityAgent",)),
        threading.Thread(target=_run, args=("PerformanceAgent",)),
    ]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.monotonic() - t0

    assert errs == []
    assert set(outputs) == {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
    assert elapsed < 1.0
