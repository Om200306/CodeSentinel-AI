from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from app.agents import graph as graph_module
from app.agents.nodes import coordinator as coord_module
from app.config import settings
from app.schemas.agent import AIReviewResult
from app.services.llm.circuit_breaker import LLMCircuitBreaker
from app.services.llm.exceptions import (
    LLMAllProvidersExhaustedError,
    LLMPrivacyPolicyError,
)
from app.services.llm.manager import LLMManager
from app.services.llm.providers.base import BaseLLMProvider, ModelSpec
from app.services.llm.providers.gemini import GeminiProvider
from app.services.llm.rate_limiter import DistributedLLMRateLimiter
from app.services.llm.retry_handler import RetryHandler
from app.services.llm.router import ModelRouter
from app.services.llm.token_tracker import TokenTracker, track_llm_usage_scope


class _MiniSchema(BaseModel):
    answer: str


class _StatusError(Exception):
    def __init__(self, msg: str, *, status_code: int, headers: dict[str, str] | None = None):
        super().__init__(msg)
        self.status_code = status_code
        self.response = SimpleNamespace(status_code=status_code, headers=headers or {})


class _StubProvider(BaseLLMProvider):
    def __init__(
        self,
        name: str,
        *,
        configured: bool = True,
        key: str = "stub-key",
        handler=None,
    ) -> None:
        self.provider_name = name
        self._configured = configured
        self._key = key
        self._handler = handler
        self.calls: list[str] = []

    def is_configured(self) -> bool:
        return self._configured

    def credential_fingerprint(self) -> str:
        return f"fp-{self._key}"

    def known_models(self) -> tuple[str, ...]:
        return ("m1", "m2")

    def get_model_spec(self, model_id: str) -> ModelSpec:
        return ModelSpec(
            provider=self.provider_name,
            model_id=model_id,
            tpm_limit=8000,
            rpm_limit=30,
            safety_ratio=0.875,
            cost_per_1k_input_usd=0.0001,
            cost_per_1k_output_usd=0.0002,
        )

    def build_chat_model(self, model_id: str, **_kwargs):
        return object()

    def invoke_structured(
        self,
        model_id: str,
        prompt: ChatPromptTemplate,
        prompt_inputs: dict,
        schema: type[_MiniSchema],
        *,
        operation_name: str,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ):
        self.calls.append(model_id)
        if self._handler is not None:
            return self._handler(model_id)
        return (
            schema(answer=f"{self.provider_name}:{model_id}"),
            [],
            {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
        )


def _setup_manager(
    monkeypatch,
    providers: dict[str, BaseLLMProvider],
) -> LLMManager:
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "SECURITY_AGENT_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_FALLBACK_PROVIDERS", "gemini,ollama")
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 1)
    monkeypatch.setattr(settings, "LLM_MAX_TOTAL_ATTEMPTS", 6)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_THRESHOLD", 2)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_RESET_SECONDS", 60)

    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    router = ModelRouter(providers=providers, rate_limiter=rl, circuit_breaker=cb)
    retry = RetryHandler(sleep_fn=lambda _s: None, jitter_fn=lambda lo, _hi: lo)
    return LLMManager(
        router=router,
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=retry,
        tracker=TokenTracker(),
    )


def test_successful_groq_and_gemini_httpx_structured_output(monkeypatch):
    prompt = ChatPromptTemplate.from_messages([("human", "{q}")])
    groq = _StubProvider("groq")
    mgr = _setup_manager(monkeypatch, {"groq": groq})

    res = mgr.invoke_structured(prompt, {"q": "hello"}, _MiniSchema, agent_name="SecurityAgent")
    assert res.parsed.answer == "groq:openai/gpt-oss-120b"
    assert res.metadata.provider == "groq"
    assert res.metadata.model == "openai/gpt-oss-120b"
    assert res.metadata.fallback_used is False
    assert res.metadata.total_tokens == 150

    # Test real GeminiProvider REST payload + usageMetadata parsing via httpx.MockTransport
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIza_fake_key_1234567890123456")

    def _gemini_transport(request: httpx.Request) -> httpx.Response:
        assert "x-goog-api-key" in request.headers
        body = json.loads(request.content.decode("utf-8"))
        assert body["generationConfig"]["responseMimeType"] == "application/json"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": '{"answer":"from-gemini"}'}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 80,
                    "candidatesTokenCount": 20,
                    "totalTokenCount": 100,
                },
            },
        )

    gemini = GeminiProvider(http_transport=httpx.MockTransport(_gemini_transport))
    parsed, warnings, usage = gemini.invoke_structured(
        "gemini-2.5-flash",
        prompt,
        {"q": "hello"},
        _MiniSchema,
        operation_name="gemini-test",
    )
    assert parsed.answer == "from-gemini"
    assert warnings == []
    assert usage == {"input_tokens": 80, "output_tokens": 20, "total_tokens": 100}


def test_fallback_chain_groq_alt_gemini_ollama_and_async(monkeypatch):
    prompt = ChatPromptTemplate.from_messages([("human", "{q}")])

    def _groq_handler(model_id: str):
        if model_id == "openai/gpt-oss-120b":
            raise _StatusError("404 model_not_found", status_code=404)
        raise _StatusError("429 Rate limit exceeded", status_code=429)

    def _gemini_handler(_model_id: str):
        raise TimeoutError("Gemini request timed out")

    groq = _StubProvider("groq", handler=_groq_handler)
    gemini = _StubProvider("gemini", handler=_gemini_handler)
    ollama = _StubProvider("ollama")

    mgr = _setup_manager(monkeypatch, {"groq": groq, "gemini": gemini, "ollama": ollama})
    monkeypatch.setattr(settings, "LLM_MAX_TOTAL_ATTEMPTS", 12)
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 0)

    res = mgr.invoke_structured(prompt, {"q": "check"}, _MiniSchema, agent_name="SecurityAgent")
    assert res.parsed.answer.startswith("ollama:")
    assert res.metadata.provider == "ollama"
    assert res.metadata.fallback_used is True
    assert "groq/openai/gpt-oss-120b" == res.metadata.fallback_from
    assert "openai/gpt-oss-120b" in groq.calls
    assert "openai/gpt-oss-20b" in groq.calls
    assert gemini.calls

    # Async invocation compatibility
    async_res = asyncio.run(
        mgr.ainvoke_structured(prompt, {"q": "check-async"}, _MiniSchema, agent_name="SecurityAgent")
    )
    assert async_res.parsed.answer.startswith("ollama:")


def test_invalid_api_key_disables_credentials_and_falls_back_without_retrying(monkeypatch):
    prompt = ChatPromptTemplate.from_messages([("human", "{q}")])
    groq = _StubProvider(
        "groq",
        key="bad-groq-key",
        handler=lambda _m: (_ for _ in ()).throw(_StatusError("Invalid API key", status_code=401)),
    )
    gemini = _StubProvider("gemini")
    mgr = _setup_manager(monkeypatch, {"groq": groq, "gemini": gemini})

    res = mgr.invoke_structured(prompt, {"q": "hi"}, _MiniSchema, agent_name="PerformanceAgent")
    assert res.metadata.provider == "gemini"
    assert res.metadata.fallback_used is True
    # 401 is NOT retried and disables Groq credentials immediately -> only 1 call to Groq!
    assert len(groq.calls) == 1

    # Next call immediately skips Groq due to disabled credentials!
    res2 = mgr.invoke_structured(prompt, {"q": "hi2"}, _MiniSchema, agent_name="SecurityAgent")
    assert res2.metadata.provider == "gemini"
    assert len(groq.calls) == 1


def test_all_providers_unavailable_and_private_repo_blocks_unauthorized_fallback(monkeypatch):
    prompt = ChatPromptTemplate.from_messages([("human", "{q}")])
    groq = _StubProvider(
        "groq",
        handler=lambda _m: (_ for _ in ()).throw(_StatusError("TPD daily quota exhausted", status_code=429)),
    )
    gemini = _StubProvider("gemini")
    ollama = _StubProvider("ollama", configured=False)

    mgr = _setup_manager(monkeypatch, {"groq": groq, "gemini": gemini, "ollama": ollama})
    monkeypatch.setattr(settings, "LLM_PRIVATE_REPO_ALLOWED_PROVIDERS", "groq,ollama")

    # Private repo must NOT fall back to Gemini when Gemini is not authorized for private repos!
    with pytest.raises(LLMAllProvidersExhaustedError):
        mgr.invoke_structured(
            prompt,
            {"q": "secret-code"},
            _MiniSchema,
            agent_name="SecurityAgent",
            is_private_repo=True,
        )
    assert gemini.calls == []

    # When NO authorized provider is configured for a private repo -> LLMPrivacyPolicyError
    groq_off = _StubProvider("groq", configured=False)
    mgr2 = _setup_manager(monkeypatch, {"groq": groq_off, "gemini": gemini, "ollama": ollama})
    with pytest.raises(LLMPrivacyPolicyError):
        mgr2.invoke_structured(
            prompt,
            {"q": "secret-code"},
            _MiniSchema,
            agent_name="SecurityAgent",
            is_private_repo=True,
        )


def test_large_repo_file_filtering_rag_fallback_and_langgraph_compatibility(monkeypatch):
    """Verify end-to-end LangGraph workflow filters junk files, handles RAG failure, and records coverage."""
    from app.agents.nodes import ai_reviewer, test_executor, test_generator
    from app.services.rag_service import rag_service

    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_1234567890")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", False)

    # Simulate RAG failure -> coordinator must gracefully fallback to non-RAG context
    monkeypatch.setattr(
        rag_service,
        "retrieve_related_context",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("embedding server down")),
    )

    from app.services.llm.manager import (
        LLMExecutionMetadata,
        LLMInvocationResult,
        llm_manager,
    )

    def _fake_manager_invoke(
        prompt,
        prompt_inputs,
        schema,
        *,
        agent_name="GeneralReviewAgent",
        operation_name="llm_call",
        **_kwargs,
    ):
        if schema is AIReviewResult:
            parsed = AIReviewResult(
                summary=f"{agent_name} completed.",
                findings=[],
                optimization_suggestions=[],
                overall_risk="low",
            )
        elif hasattr(schema, "model_fields") and "generated_tests" in schema.model_fields:
            parsed = schema(generated_tests=[])
        else:
            parsed = schema(findings=[], optimization_suggestions=[], observations=[f"{agent_name} ok"])

        return LLMInvocationResult(
            parsed=parsed,
            warnings=[],
            usage={"input_tokens": 200, "output_tokens": 50, "total_tokens": 250},
            metadata=LLMExecutionMetadata(
                agent=agent_name,
                provider="groq",
                model="openai/gpt-oss-20b",
                estimated_input_tokens=210,
                input_tokens=200,
                output_tokens=50,
                total_tokens=250,
                remaining_budget=6750,
                rate_limit_wait_seconds=0.0,
                retry_count=0,
                fallback_used=False,
                fallback_from=None,
                duration_ms=15.0,
                estimated_cost_usd=0.00003,
            ),
        )

    monkeypatch.setattr(llm_manager, "invoke_structured", _fake_manager_invoke)
    monkeypatch.setattr(ai_reviewer, "llm", None)
    monkeypatch.setattr(test_generator, "llm", None)
    monkeypatch.setattr(
        test_executor,
        "PythonDockerTestRunner",
        lambda: SimpleNamespace(run_tests=lambda files, generated_tests: {"status": "passed"}),
    )

    # Include valid code + files that must be excluded & recorded in skipped_files
    repo_files = [
        {
            "file_path": "app/service.py",
            "language": "Python",
            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
        },
        {
            "file_path": "node_modules/pkg/index.js",
            "language": "JavaScript",
            "content": "module.exports = 1;\n",
        },
        {
            "file_path": "dist/app.min.js",
            "language": "JavaScript",
            "content": "function a(){return 1}",
        },
        {
            "file_path": "package-lock.json",
            "language": "JSON",
            "content": '{"lockfileVersion": 3}',
        },
    ]

    compiled = graph_module.build_multi_agent_review_graph()
    with track_llm_usage_scope():
        out = graph_module.run_review_workflow(
            {
                "files": repo_files,
                "focus_files": ["app/service.py"],
                "repository": "octocat/demo",
                "branch": "main",
                "commit_sha": "sha-1",
                "use_llm": True,
                "enable_multi_agent": True,
            },
            compiled_graph=compiled,
        )

    report = out["report"]
    assert report["status"] in {"completed", "partial"}
    assert report["rag_status"]["status"] == "fallback_non_rag"
    skipped_paths = {s["file_path"] for s in report["skipped_files"]}
    assert "node_modules/pkg/index.js" in skipped_paths
    assert "dist/app.min.js" in skipped_paths
    assert "package-lock.json" in skipped_paths
    assert report["coverage"]["incomplete_coverage"] is True
    assert coord_module is not None


def test_parallel_agents_queue_for_single_permit_without_clock_mismatch(monkeypatch):
    """Reproduces the monotonic vs epoch clock bug and verifies multiple agents queue cleanly."""
    import threading
    import time as real_time

    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 1)
    monkeypatch.setattr(settings, "LLM_PROVIDER_MAX_CONCURRENT_REQUESTS", 1)
    monkeypatch.setattr(settings, "LLM_MODEL_MAX_CONCURRENT_REQUESTS", 1)
    monkeypatch.setattr(settings, "LLM_MAX_WAIT_SECONDS", 5.0)
    monkeypatch.setattr(settings, "LLM_REQUEST_TIMEOUT_SECONDS", 5.0)

    active = {"cur": 0, "peak": 0}
    lock = threading.Lock()

    def _slow_handler(model_id: str):
        with lock:
            active["cur"] += 1
            active["peak"] = max(active["peak"], active["cur"])
        real_time.sleep(0.08)
        with lock:
            active["cur"] -= 1
        return (
            _MiniSchema(answer=f"ok:{model_id}"),
            [],
            {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
        )

    groq = _StubProvider("groq", handler=_slow_handler)
    # Use default real time.time() + time.monotonic() in rate limiter!
    rl = DistributedLLMRateLimiter()
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    mgr = LLMManager(
        router=ModelRouter(providers={"groq": groq}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(),
        tracker=TokenTracker(),
    )

    prompt = ChatPromptTemplate.from_messages([("human", "{q}")])
    results: list[str] = []
    errors: list[Exception] = []

    def _run_agent(agent_name: str):
        try:
            res = mgr.invoke_structured(prompt, {"q": agent_name}, _MiniSchema, agent_name=agent_name)
            results.append(res.parsed.answer)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=_run_agent, args=(name,))
        for name in ("SecurityAgent", "BugDetectionAgent", "PerformanceAgent", "ArchitectureAgent")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(results) == 4
    assert active["peak"] == 1


def test_global_concurrency_timeout_does_not_exhaust_models_or_trip_circuit(monkeypatch):
    from app.services.llm.exceptions import LLMConcurrencyTimeoutError

    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 1)
    monkeypatch.setattr(settings, "LLM_MAX_WAIT_SECONDS", 0.05)

    groq = _StubProvider("groq")
    gemini = _StubProvider("gemini")
    rl = DistributedLLMRateLimiter()
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    mgr = LLMManager(
        router=ModelRouter(providers={"groq": groq, "gemini": gemini}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
    )

    # Occupy the single global concurrency permit
    held_spec = groq.get_model_spec("openai/gpt-oss-20b")
    held = rl.acquire(held_spec, 100)
    try:
        prompt = ChatPromptTemplate.from_messages([("human", "{q}")])
        with pytest.raises(LLMConcurrencyTimeoutError):
            mgr.invoke_structured(
                prompt,
                {"q": "blocked"},
                _MiniSchema,
                agent_name="SecurityAgent",
                max_wait_seconds=0.05,
            )
        # Neither Groq fallback models nor Gemini were called, and circuit stays closed!
        assert groq.calls == []
        assert gemini.calls == []
        assert cb.is_available("groq", "openai/gpt-oss-120b") == (True, None)
    finally:
        rl.release(held)


def test_permit_released_after_exception_and_404_excludes_unavailable_model(monkeypatch):
    from app.services.llm.providers.groq import GroqProvider

    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 1)
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_1234567890")
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", False)
    monkeypatch.setattr(settings, "GROQ_DISABLED_MODELS", "")

    class _Groq404ThenOk(GroqProvider):
        def __init__(self):
            super().__init__()
            self.calls: list[str] = []

        def invoke_structured(self, model_id, prompt, prompt_inputs, schema, **_kw):
            self.calls.append(model_id)
            if model_id == "qwen/qwen3-32b":
                raise _StatusError("404 model_not_found", status_code=404)
            return schema(answer=f"ok:{model_id}"), [], {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}

    groq = _Groq404ThenOk()
    rl = DistributedLLMRateLimiter(sleep_fn=lambda _s: None)
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    cb.reset_memory()
    mgr = LLMManager(
        router=ModelRouter(providers={"groq": groq}, rate_limiter=rl, circuit_breaker=cb),
        rate_limiter=rl,
        circuit_breaker=cb,
        retry_handler=RetryHandler(sleep_fn=lambda _s: None),
    )

    prompt = ChatPromptTemplate.from_messages([("human", "{q}")])
    res1 = mgr.invoke_structured(
        prompt,
        {"q": "1"},
        _MiniSchema,
        agent_name="ArchitectureAgent",
        primary_model="qwen/qwen3-32b",
    )
    assert res1.parsed.answer == "ok:openai/gpt-oss-20b"
    assert groq.calls == ["qwen/qwen3-32b", "openai/gpt-oss-20b"]

    # Permit was released after the 404 exception AND qwen/qwen3-32b is now permanently excluded!
    ok_valid, _ = groq.validate_model("qwen/qwen3-32b")
    assert ok_valid is False

    res2 = mgr.invoke_structured(
        prompt,
        {"q": "2"},
        _MiniSchema,
        agent_name="ArchitectureAgent",
        primary_model="qwen/qwen3-32b",
    )
    assert res2.parsed.answer == "ok:openai/gpt-oss-20b"


def test_sequential_multi_agent_mode_and_required_agent_failure_partial_report(monkeypatch):
    from app.agents.nodes import specialized_agents

    monkeypatch.setattr(settings, "MULTI_AGENT_EXECUTION_MODE", "sequential")
    assert graph_module.should_run_sequential_agents() is True

    monkeypatch.setattr(graph_module, "code_analyzer_node", lambda _st: {"static_findings": []})
    monkeypatch.setattr(graph_module, "test_generator_node", lambda _st: {"generated_tests": []})
    monkeypatch.setattr(
        graph_module,
        "test_executor_node",
        lambda _st: {"test_execution_results": {"status": "skipped"}},
    )

    order: list[str] = []

    def _fail_security(_state):
        order.append("SecurityAgent")
        raise RuntimeError("SecurityAgent unavailable")

    orig_bug = specialized_agents._run_bug_agent
    orig_perf = specialized_agents._run_performance_agent
    orig_arch = specialized_agents._run_architecture_agent

    monkeypatch.setattr(specialized_agents, "_run_security_agent", _fail_security)
    monkeypatch.setattr(
        specialized_agents,
        "_run_bug_agent",
        lambda st: (order.append("BugDetectionAgent"), orig_bug(st))[1],
    )
    monkeypatch.setattr(
        specialized_agents,
        "_run_performance_agent",
        lambda st: (order.append("PerformanceAgent"), orig_perf(st))[1],
    )
    monkeypatch.setattr(
        specialized_agents,
        "_run_architecture_agent",
        lambda st: (order.append("ArchitectureAgent"), orig_arch(st))[1],
    )

    compiled = graph_module.build_multi_agent_review_graph()
    out = graph_module.run_review_workflow(
        {
            "files": [
                {
                    "file_path": "app/demo.py",
                    "language": "Python",
                    "content": "def f(x):\n    return x\n",
                }
            ],
            "repository": "octocat/demo",
            "branch": "main",
            "commit_sha": "sha-seq",
            "use_llm": False,
            "enable_multi_agent": True,
        },
        compiled_graph=compiled,
    )

    assert order == ["SecurityAgent", "BugDetectionAgent", "PerformanceAgent", "ArchitectureAgent"]
    report = out["report"]
    assert report["status"] == "partial"
    assert report["ai_review_status"] == "partial"
    assert report["agent_execution"]["succeeded_agents"] == 3
    assert report["agent_execution"]["failed_agents"] == 1
    assert report["coverage"]["required_agents_failed"] == ["SecurityAgent"]
