from __future__ import annotations

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from fastapi.testclient import TestClient
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda

from app.agents.nodes import (
    coordinator,
    specialized_agents,
    test_generator,
)
from app.api.routes import health as health_route
from app.config import settings
from app.core.security import redact_secrets
from app.main import app
from app.schemas.multi_agent import SpecializedLLMAgentResponse
from app.services.embedding_service import EmbeddingService
from app.services.llm.circuit_breaker import LLMCircuitBreaker
from app.services.llm.exceptions import classify_llm_error
from app.services.llm.manager import LLMManager
from app.services.llm.providers.groq import GroqProvider
from app.services.llm.providers.openai import OpenAIProvider
from app.services.llm.rate_limiter import DistributedLLMRateLimiter
from app.services.llm.retry_handler import RetryHandler
from app.services.llm.router import ModelRouter
from app.services.llm.token_tracker import TokenTracker


def test_unified_three_var_llm_and_embedding_config_across_providers(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "SECURITY_AGENT_MODEL", "")
    monkeypatch.setattr(settings, "BUG_DETECTION_AGENT_MODEL", "")
    monkeypatch.setattr(settings, "PERFORMANCE_AGENT_MODEL", "")
    monkeypatch.setattr(settings, "ARCHITECTURE_AGENT_MODEL", "")
    monkeypatch.setattr(settings, "TEST_GENERATOR_AGENT_MODEL", "")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", False)

    # 1. Groq with unified vars
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr(settings, "LLM_API_KEY", "gsk_unified_secret_1234567890")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)

    assert settings.resolve_llm_api_key("groq") == "gsk_unified_secret_1234567890"
    assert settings.resolve_llm_api_key("openai") == ""
    assert settings.resolve_llm_api_key("gemini") == ""

    router = ModelRouter()
    for agent in ("SecurityAgent", "BugDetectionAgent", "PerformanceAgent", "TestGeneratorAgent"):
        cands, _ = router.resolve_candidates(agent_name=agent)
        assert len(cands) == 1
        assert cands[0].provider_name == "groq"
        assert cands[0].model_id == "llama-3.3-70b-versatile"

    # 2. OpenAI reasoning model with unified vars (omits temperature)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_MODEL", "o3-mini")
    monkeypatch.setattr(settings, "LLM_API_KEY", "sk-unified-openai-1234567890")
    oa = OpenAIProvider()
    assert oa.is_configured() is True
    o3_spec = oa.get_model_spec("o3-mini")
    assert o3_spec.is_reasoning_model is True
    assert o3_spec.supports_temperature is False
    cands_oa, _ = ModelRouter().resolve_candidates(agent_name="SecurityAgent")
    assert cands_oa[0].provider_name == "openai"
    assert cands_oa[0].model_id == "o3-mini"

    # 3. Gemini with unified vars
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "LLM_MODEL", "gemini-2.5-pro")
    monkeypatch.setattr(settings, "LLM_API_KEY", "AIzaUnifiedGeminiKey123456789012")
    cands_gem, _ = ModelRouter().resolve_candidates(agent_name="ArchitectureAgent")
    assert cands_gem[0].provider_name == "gemini"
    assert cands_gem[0].model_id == "gemini-2.5-pro"

    # 4. Embedding 3-var contract + secret redaction
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "openai")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "text-embedding-3-large")
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "sk-embed-only-1234567890")
    emb = EmbeddingService()
    assert emb.resolve_provider_and_model() == ("openai", "text-embedding-3-large")
    assert settings.resolve_embedding_api_key("openai") == "sk-embed-only-1234567890"

    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "auto")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "")
    monkeypatch.setattr(settings, "EMBEDDING_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    assert emb.resolve_provider_and_model()[0] == "local"

    redacted = redact_secrets("LLM_API_KEY=my_secret_value_123 EMBEDDING_API_KEY=emb_secret_123")
    assert "my_secret_value_123" not in redacted
    assert "emb_secret_123" not in redacted


def test_soft_time_limit_exceeded_propagates_and_does_not_trip_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "LLM_API_KEY", "gsk_test_1234567890123456")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_THRESHOLD", 5)

    with pytest.raises(SoftTimeLimitExceeded):
        classify_llm_error(SoftTimeLimitExceeded(), provider="groq", model="openai/gpt-oss-120b")

    # Unknown internal bug does not trip circuit breaker
    internal_err = classify_llm_error(KeyError("bad_key"), provider="groq", model="openai/gpt-oss-120b")
    assert internal_err.trip_circuit is False

    # Single TimeoutError increments failures=1 without opening circuit (threshold=5)
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()

    class _SoftTimeoutGroq(GroqProvider):
        def invoke_structured(self, model_id, prompt, prompt_inputs, schema, **kwargs):
            raise SoftTimeLimitExceeded()

    mgr = LLMManager(
        router=ModelRouter(providers={"groq": _SoftTimeoutGroq()}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=lambda _s: None),
        tracker=TokenTracker(),
    )

    with pytest.raises(SoftTimeLimitExceeded):
        mgr.invoke_structured(
            ChatPromptTemplate.from_messages([("human", "{q}")]),
            {"q": "hello"},
            SpecializedLLMAgentResponse,
            agent_name="SecurityAgent",
        )

    ok, _ = cb.is_available("groq", "openai/gpt-oss-120b")
    assert ok is True

    # _run_agent_safely must re-raise SoftTimeLimitExceeded
    with pytest.raises(SoftTimeLimitExceeded):
        specialized_agents._run_agent_safely(
            "SecurityAgent",
            {"files": []},
            lambda _st: (_ for _ in ()).throw(SoftTimeLimitExceeded()),
        )

    # test_generator_node batch loop must propagate SoftTimeLimitExceeded (not continue to batch 2)
    monkeypatch.setattr(test_generator, "llm", object())
    batch_calls = {"n": 0}

    def _tg_timeout(*_a, **_kw):
        batch_calls["n"] += 1
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(test_generator, "invoke_structured_with_fallback", _tg_timeout)
    monkeypatch.setattr(settings, "LLM_MAX_INPUT_TOKENS", 250)
    monkeypatch.setattr(settings, "LLM_OUTPUT_TOKEN_RESERVE", 200)
    monkeypatch.setattr(settings, "LLM_TPM_LIMIT", 2000)

    with pytest.raises(SoftTimeLimitExceeded):
        test_generator.test_generator_node({
            "files": [
                {"file_path": "a.py", "language": "Python", "content": "def a():\n    return 1\n" * 60},
                {"file_path": "b.py", "language": "Python", "content": "def b():\n    return 2\n" * 60},
            ],
            "ai_review": {},
            "errors": [],
        })
    assert batch_calls["n"] == 1


def test_truncated_specialist_recovery_and_estimated_token_tracking(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "LLM_API_KEY", "gsk_test_1234567890123456")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", False)

    class _TruncatedErr(Exception):
        def __init__(self, partial: str):
            self.status_code = 400
            self.body = {
                "error": {
                    "code": "json_validate_failed",
                    "message": "max completion tokens reached before generating a valid document",
                    "failed_generation": partial,
                }
            }
            super().__init__(f"Error code: 400 - {self.body}")

    # Truncated mid-second-finding before optimization_suggestions & observations!
    partial_json = (
        '{"findings": ['
        '{"category": "bug", "severity": "high", "confidence": 0.9, "title": "Null check missing", '
        '"description": "Missing guard.", "file_path": "app/a.py", "line": 4, '
        '"evidence": "x.strip()", "recommendation": "Check x first."}, '
        '{"category": "bug", "severity": "low", "title": "Truncated item'
    )

    class _TruncatedGroq(GroqProvider):
        def build_chat_model(self, model_id, **_kw):
            class _FakeChat:
                def with_structured_output(self, *_a, **_k):
                    return RunnableLambda(lambda _in: (_ for _ in ()).throw(_TruncatedErr(partial_json)))

                def invoke(self, _msgs):
                    raise AssertionError("Should recover complete finding without calling json_mode")
            return _FakeChat()

    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    mgr = LLMManager(
        router=ModelRouter(providers={"groq": _TruncatedGroq()}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=lambda _s: None),
        tracker=TokenTracker(),
    )

    res = mgr.invoke_structured(
        ChatPromptTemplate.from_messages([("human", "{code}")]),
        {"code": "def foo(x):\n    return x.strip()\n"},
        SpecializedLLMAgentResponse,
        agent_name="BugDetectionAgent",
    )
    assert len(res.parsed.findings) == 1
    assert res.parsed.findings[0].title == "Null check missing"
    assert res.metadata.total_tokens > 0
    assert res.metadata.estimated_cost_usd > 0.0
    assert res.metadata.repair_attempts == 1


def test_dynamic_header_limits_429_refund_and_test_gen_filtering(monkeypatch):
    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    groq = GroqProvider()
    spec = groq.get_model_spec("openai/gpt-oss-20b")

    rl.observe_provider_headers(
        "groq",
        spec.quota_scope,
        {"x-ratelimit-limit-tokens": "40000", "x-ratelimit-limit-requests": "100"},
    )
    eff_tpm, eff_rpm = rl.get_effective_limits(spec)
    assert eff_tpm == int(40000 * spec.safety_ratio)
    assert eff_rpm == 100

    # Test generation file selection skips test files and low-priority assets without findings
    selected = test_generator.select_files_for_test_generation(
        [
            {"file_path": "tests/test_app.py", "content": "def test_x(): pass"},
            {"file_path": "public/js/app.js", "content": "console.log(1);"},
            {"file_path": "app/service.py", "content": "def run(): return 1"},
            {"file_path": "app/auth.py", "content": "def login(): return True"},
        ],
        ai_review={"findings": [{"file_path": "app/auth.py"}]},
        max_files=2,
    )
    paths = [f["file_path"] for f in selected]
    assert "tests/test_app.py" not in paths
    assert "public/js/app.js" not in paths
    assert paths[0] == "app/auth.py"

    # generate_tests=False disables test generation cleanly
    assert test_generator.test_generator_node({"files": [{"file_path": "a.py", "content": "x=1"}], "generate_tests": False}) == {"generated_tests": []}


def test_verify_ai_findings_filters_js_number_false_positive_and_bounds_lines():
    files = [
        {
            "file_path": "public/js/app.js",
            "content": "function fmt(val) {\n  return Number(val).toFixed(2);\n}\n",
        }
    ]
    raw_findings = [
        {
            "file_path": "public/js/app.js",
            "category": "bug",
            "severity": "medium",
            "confidence": 0.9,
            "title": "TypeError when calling Number(undefined).toFixed(2)",
            "description": "Number(undefined).toFixed(2) throws a TypeError at runtime.",
            "evidence": "Number(val).toFixed(2)",
            "line": 2,
            "recommendation": "Check for undefined.",
        },
        {
            "file_path": "nonexistent.js",
            "category": "bug",
            "severity": "low",
            "confidence": 0.8,
            "title": "Ghost file issue",
            "evidence": "foo()",
            "line": 1,
        },
        {
            "file_path": "public/js/app.js",
            "category": "quality",
            "severity": "low",
            "confidence": 0.85,
            "title": "Fabricated evidence & bad line",
            "description": "Some issue",
            "evidence": "definitely_not_in_source_file()",
            "line": 999,
        },
    ]
    verified = coordinator.verify_ai_findings(raw_findings, files)
    assert len(verified) == 1
    assert verified[0]["title"] == "Fabricated evidence & bad line"
    assert verified[0]["line"] is None
    assert verified[0]["confidence"] <= 0.45


def test_ready_endpoint_reports_llm_check_without_leaking_key(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(settings, "LLM_API_KEY", "sk-secret-ready-1234567890")
    monkeypatch.setattr(health_route, "check_database_connection", lambda: True)
    monkeypatch.setattr(health_route, "check_redis_connection", lambda: True)

    with TestClient(app) as client:
        resp = client.get("/ready")
        assert resp.status_code == 200
        body = resp.json()
        assert body["checks"]["llm"]["status"] == "ok"
        assert body["checks"]["llm"]["provider"] == "openai"
        assert body["checks"]["llm"]["model"] == "gpt-4o-mini"
        assert "sk-secret-ready" not in resp.text
