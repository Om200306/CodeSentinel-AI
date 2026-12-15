from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass

from app.config import settings
from app.services.llm.circuit_breaker import LLMCircuitBreaker, llm_circuit_breaker
from app.services.llm.providers.base import BaseLLMProvider, ModelSpec
from app.services.llm.providers.gemini import GeminiProvider
from app.services.llm.providers.groq import GroqProvider
from app.services.llm.providers.ollama import OllamaProvider
from app.services.llm.providers.openai import OpenAIProvider
from app.services.llm.rate_limiter import (
    DistributedLLMRateLimiter,
    distributed_llm_rate_limiter,
)

logger = logging.getLogger(__name__)

_AGENT_SETTING_ATTRS: dict[str, str] = {
    "SecurityAgent": "SECURITY_AGENT_MODEL",
    "BugDetectionAgent": "BUG_DETECTION_AGENT_MODEL",
    "PerformanceAgent": "PERFORMANCE_AGENT_MODEL",
    "ArchitectureAgent": "ARCHITECTURE_AGENT_MODEL",
    "TestGeneratorAgent": "TEST_GENERATOR_AGENT_MODEL",
    "ReportGeneratorAgent": "REPORT_GENERATOR_AGENT_MODEL",
    "GeneralReviewAgent": "GENERAL_REVIEW_AGENT_MODEL",
    "AIReviewAgent": "GENERAL_REVIEW_AGENT_MODEL",
}

_GROQ_ALTERNATIVE_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
)


@dataclass(slots=True)
class RouteCandidate:
    """Resolved (provider, model, spec) entry in priority order."""

    provider_name: str
    model_id: str
    provider: BaseLLMProvider
    spec: ModelSpec
    is_fallback: bool = False
    headroom_tpm: int = 0
    headroom_rpm: int = 0
    cooldown_remaining: float = 0.0


@dataclass(slots=True)
class SkippedRoute:
    """Diagnostic record explaining why a provider/model route was excluded."""

    provider_name: str
    model_id: str
    reason: str


class ModelRouter:
    """Agent-aware, capability-validated, rate-limit-conscious model router."""

    def __init__(
        self,
        *,
        providers: dict[str, BaseLLMProvider] | None = None,
        rate_limiter: DistributedLLMRateLimiter | None = None,
        circuit_breaker: LLMCircuitBreaker | None = None,
    ) -> None:
        self._providers: dict[str, BaseLLMProvider] = providers or {
            "groq": GroqProvider(),
            "gemini": GeminiProvider(),
            "ollama": OllamaProvider(),
            "openai": OpenAIProvider(),
        }
        self._rate_limiter = rate_limiter or distributed_llm_rate_limiter
        self._circuit_breaker = circuit_breaker or llm_circuit_breaker

    @property
    def providers(self) -> dict[str, BaseLLMProvider]:
        return self._providers

    def get_provider(self, name: str) -> BaseLLMProvider | None:
        return self._providers.get((name or "").strip().lower())

    def resolve_agent_primary_model(self, agent_name: str | None, provider_name: str) -> str:
        """Determine the configured primary model ID for a logical agent and provider."""
        norm_provider = (provider_name or "").strip().lower()
        if norm_provider == "groq":
            if agent_name and agent_name in _AGENT_SETTING_ATTRS:
                configured = str(getattr(settings, _AGENT_SETTING_ATTRS[agent_name], "") or "").strip()
                if configured:
                    return configured
            return settings.effective_groq_model
        if norm_provider == "gemini":
            return (settings.GEMINI_MODEL or "gemini-2.5-flash").strip()
        if norm_provider == "ollama":
            if settings.LLM_PROVIDER.strip().lower() == "ollama" and settings.LLM_MODEL.strip():
                return settings.LLM_MODEL.strip()
            return (settings.OLLAMA_MODEL or settings.LLM_MODEL or "qwen3:1.7b").strip()
        if norm_provider == "openai":
            if settings.LLM_PROVIDER.strip().lower() == "openai" and settings.LLM_MODEL.strip():
                return settings.LLM_MODEL.strip()
            return (settings.OPENAI_MODEL or "gpt-4o-mini").strip()
        return (settings.LLM_MODEL or "").strip()

    def _build_raw_route_plan(
        self,
        *,
        agent_name: str | None,
        primary_provider: str | None = None,
        primary_model: str | None = None,
        fallback_models: Iterable[str] | None = None,
    ) -> list[tuple[str, str, bool]]:
        chosen_primary = (primary_provider or settings.LLM_PROVIDER or "groq").strip().lower()
        chosen_model = (
            primary_model.strip()
            if isinstance(primary_model, str) and primary_model.strip()
            else self.resolve_agent_primary_model(agent_name, chosen_primary)
        )

        plan: list[tuple[str, str, bool]] = []
        seen: set[tuple[str, str]] = set()

        def _add(prov: str, mod: str, is_fb: bool) -> None:
            key = (prov.strip().lower(), mod.strip())
            if not key[0] or not key[1] or key in seen:
                return
            seen.add(key)
            plan.append((key[0], key[1], is_fb))

        _add(chosen_primary, chosen_model, False)

        if not settings.LLM_FALLBACK_ENABLED:
            return plan

        # Agent-specific or provider-local alternative models first (e.g. Groq 120B -> 20B / Qwen).
        if fallback_models:
            for mod in fallback_models:
                _add(chosen_primary, mod, True)

        if chosen_primary == "groq":
            default_groq = settings.effective_groq_model
            if default_groq != chosen_model:
                _add("groq", default_groq, True)
            for alt in _GROQ_ALTERNATIVE_MODELS:
                _add("groq", alt, True)

        # Secondary fallback providers in configured priority order.
        for fb_provider in settings.fallback_providers_list:
            if fb_provider == chosen_primary:
                continue
            fb_model = self.resolve_agent_primary_model(agent_name, fb_provider)
            _add(fb_provider, fb_model, True)
            if fb_provider == "gemini" and fb_model != "gemini-2.5-flash-lite":
                _add("gemini", "gemini-2.5-flash-lite", True)

        return plan

    def resolve_candidates(
        self,
        *,
        agent_name: str | None = None,
        primary_provider: str | None = None,
        primary_model: str | None = None,
        fallback_models: Iterable[str] | None = None,
        require_structured_output: bool = True,
        is_private_repo: bool = False,
        allowed_providers: Iterable[str] | None = None,
        estimated_tokens: int = 0,
    ) -> tuple[list[RouteCandidate], list[SkippedRoute]]:
        """Return ordered eligible RouteCandidates and diagnostics for skipped routes."""
        plan = self._build_raw_route_plan(
            agent_name=agent_name,
            primary_provider=primary_provider,
            primary_model=primary_model,
            fallback_models=fallback_models,
        )

        authorized_private: set[str] | None = None
        if is_private_repo:
            authorized_private = (
                {p.strip().lower() for p in allowed_providers if p and p.strip()}
                if allowed_providers is not None
                else settings.private_repo_allowed_providers_set
            )

        eligible: list[RouteCandidate] = []
        skipped: list[SkippedRoute] = []

        for prov_name, model_id, is_fb in plan:
            provider = self.get_provider(prov_name)
            if provider is None:
                skipped.append(SkippedRoute(prov_name, model_id, "unknown_provider"))
                continue

            if not provider.is_configured():
                skipped.append(SkippedRoute(prov_name, model_id, "provider_not_configured"))
                continue

            if authorized_private is not None and prov_name not in authorized_private:
                skipped.append(SkippedRoute(prov_name, model_id, "private_repo_unauthorized"))
                continue

            valid_model, reason = provider.validate_model(model_id)
            if not valid_model:
                skipped.append(SkippedRoute(prov_name, model_id, reason or "invalid_model"))
                continue

            spec = provider.get_model_spec(model_id)
            if require_structured_output and not spec.supports_structured_output:
                skipped.append(SkippedRoute(prov_name, model_id, "unsupported_structured_output"))
                continue

            cred_fp = provider.credential_fingerprint()
            cb_ok, cb_reason = self._circuit_breaker.is_available(
                prov_name,
                spec.model_id,
                credential_fp=cred_fp,
            )
            if not cb_ok:
                skipped.append(SkippedRoute(prov_name, spec.model_id, cb_reason or "circuit_open"))
                continue

            used_tpm, used_rpm = self._rate_limiter.get_usage_snapshot(spec)
            headroom = max(0, spec.effective_tpm_limit - used_tpm)
            headroom_rpm = max(0, int(spec.rpm_limit) - used_rpm)
            cooldown_rem = self._rate_limiter.get_cooldown_remaining(prov_name, spec.quota_scope)
            eligible.append(
                RouteCandidate(
                    provider_name=prov_name,
                    model_id=spec.model_id,
                    provider=provider,
                    spec=spec,
                    is_fallback=is_fb,
                    headroom_tpm=headroom,
                    headroom_rpm=headroom_rpm,
                    cooldown_remaining=cooldown_rem,
                )
            )

        # Rate-limit-aware scheduling: if primary lacks headroom or is in long cooldown while an
        # eligible independent-quota alternative has immediate capacity, promote the ready candidate
        # to avoid ~58s rate-limit stalls.
        if len(eligible) > 1:
            wait_threshold = max(0.0, float(settings.LLM_RATE_LIMIT_FALLBACK_WAIT_THRESHOLD_SECONDS))

            def _needed_tokens(cand: RouteCandidate) -> int:
                if estimated_tokens <= 0:
                    return 0
                expected_out = min(cand.spec.max_output_tokens, max(200, estimated_tokens // 4))
                return estimated_tokens + expected_out

            def _is_blocked(cand: RouteCandidate) -> bool:
                needed = _needed_tokens(cand)
                return (
                    cand.cooldown_remaining > wait_threshold
                    or cand.headroom_rpm <= 0
                    or (needed > 0 and cand.headroom_tpm < needed)
                )

            primary_cand = eligible[0]
            if _is_blocked(primary_cand):
                ready_alts = [c for c in eligible[1:] if not _is_blocked(c)]
                if ready_alts:
                    ready_alts.sort(
                        key=lambda c: (c.provider_name == primary_cand.provider_name, c.headroom_tpm),
                        reverse=True,
                    )
                    remaining = [c for c in eligible if c not in ready_alts]
                    eligible = [*ready_alts, *remaining]

        return eligible, skipped
