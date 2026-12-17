from __future__ import annotations

import httpx

from app.config import settings
from app.services.llm.circuit_breaker import LLMCircuitBreaker
from app.services.llm.providers.groq import GroqProvider
from app.services.llm.rate_limiter import DistributedLLMRateLimiter
from app.services.llm.router import ModelRouter


def _configure_all_providers(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_FALLBACK_PROVIDERS", "gemini,ollama")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_test_1234567890")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIza_test_1234567890")
    monkeypatch.setattr(settings, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setattr(settings, "SECURITY_AGENT_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "ARCHITECTURE_AGENT_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "TEST_GENERATOR_AGENT_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "PERFORMANCE_AGENT_MODEL", "openai/gpt-oss-20b")


def test_agent_specific_model_routing_and_missing_provider_exclusion(monkeypatch):
    _configure_all_providers(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "OLLAMA_ENABLED", False)

    cb = LLMCircuitBreaker()
    rl = DistributedLLMRateLimiter()
    router = ModelRouter(rate_limiter=rl, circuit_breaker=cb)

    sec_cands, skipped = router.resolve_candidates(agent_name="SecurityAgent")
    assert sec_cands[0].provider_name == "groq"
    assert sec_cands[0].model_id == "openai/gpt-oss-120b"
    assert all(c.provider_name == "groq" for c in sec_cands)
    assert any(s.provider_name == "gemini" and s.reason == "provider_not_configured" for s in skipped)
    assert any(s.provider_name == "ollama" and s.reason == "provider_not_configured" for s in skipped)

    arch_cands, _ = router.resolve_candidates(agent_name="ArchitectureAgent")
    assert arch_cands[0].model_id == "openai/gpt-oss-20b"

    test_cands, _ = router.resolve_candidates(agent_name="TestGeneratorAgent")
    assert test_cands[0].model_id == "openai/gpt-oss-20b"

    perf_cands, _ = router.resolve_candidates(agent_name="PerformanceAgent")
    assert perf_cands[0].model_id == "openai/gpt-oss-20b"


def test_groq_disabled_and_remote_models_endpoint_validation(monkeypatch):
    _configure_all_providers(monkeypatch)
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_live_mock_key_1234567890123456")

    def _groq_models_transport(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/openai/v1/models")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "openai/gpt-oss-20b", "active": True},
                    {"id": "openai/gpt-oss-120b", "active": True},
                ]
            },
        )

    groq = GroqProvider(http_transport=httpx.MockTransport(_groq_models_transport))
    # qwen/qwen3-32b is excluded by GROQ_DISABLED_MODELS
    ok_qwen, reason_qwen = groq.validate_model("qwen/qwen3-32b")
    assert ok_qwen is False
    assert "disabled" in (reason_qwen or "").lower()

    # llama-3.3-70b-versatile is excluded when absent from /openai/v1/models catalog
    ok_llama, reason_llama = groq.validate_model("llama-3.3-70b-versatile")
    assert ok_llama is False
    assert "/models" in (reason_llama or "")

    ok_oss, _ = groq.validate_model("openai/gpt-oss-120b")
    assert ok_oss is True


def test_model_validation_and_private_repo_provider_authorization(monkeypatch):
    _configure_all_providers(monkeypatch)
    monkeypatch.setattr(settings, "LLM_PRIVATE_REPO_ALLOWED_PROVIDERS", "groq,ollama")

    router = ModelRouter(
        rate_limiter=DistributedLLMRateLimiter(),
        circuit_breaker=LLMCircuitBreaker(),
    )

    priv_cands, skipped = router.resolve_candidates(
        agent_name="SecurityAgent",
        is_private_repo=True,
    )
    assert all(c.provider_name in {"groq", "ollama"} for c in priv_cands)
    assert any(s.provider_name == "gemini" and s.reason == "private_repo_unauthorized" for s in skipped)

    groq_prov = router.get_provider("groq")
    ok, reason = groq_prov.validate_model("qwen3:1.7b")
    assert ok is False
    assert "Ollama tag" in (reason or "")


def test_rate_limit_aware_alternative_ordering(monkeypatch):
    _configure_all_providers(monkeypatch)
    rl = DistributedLLMRateLimiter()
    rl.reset_memory()
    cb = LLMCircuitBreaker()
    router = ModelRouter(rate_limiter=rl, circuit_breaker=cb)

    spec_120b = router.get_provider("groq").get_model_spec("openai/gpt-oss-120b")
    res = rl.acquire(spec_120b, 6500)
    rl.release(res)

    cands, _ = router.resolve_candidates(
        agent_name="SecurityAgent",
        estimated_tokens=2000,
    )
    # Unsaturated independent-quota Groq model is promoted ahead of saturated 120B to avoid ~58s wait
    assert cands[0].model_id != "openai/gpt-oss-120b"
    assert cands[0].headroom_tpm >= 2000
    assert any(c.model_id == "openai/gpt-oss-120b" and c.headroom_tpm < 2000 for c in cands[1:])
