from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, TypeVar

from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from app.agents.token_budget import estimate_tokens
from app.config import settings
from app.core.metrics import metrics_registry
from app.core.security import redact_secrets
from app.services.llm.circuit_breaker import LLMCircuitBreaker, llm_circuit_breaker
from app.services.llm.exceptions import (
    ClassifiedLLMError,
    LLMAllProvidersExhaustedError,
    LLMConcurrencyTimeoutError,
    LLMErrorCategory,
    LLMPrivacyPolicyError,
    LLMQuotaWaitTimeoutError,
    classify_llm_error,
    is_fatal_cancellation_error,
)
from app.services.llm.providers.base import BaseLLMProvider, ModelSpec
from app.services.llm.rate_limiter import (
    DistributedLLMRateLimiter,
    RateLimitReservation,
    distributed_llm_rate_limiter,
)
from app.services.llm.retry_handler import RetryHandler
from app.services.llm.router import ModelRouter
from app.services.llm.structured_output import supports_param
from app.services.llm.token_tracker import (
    TokenTracker,
    compute_estimated_cost,
    token_tracker,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_JOB_DEADLINE_CTX: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "codesentinel_job_deadline_monotonic",
    default=None,
)


@contextlib.contextmanager
def job_deadline_scope(deadline_monotonic: float | None) -> Iterator[None]:
    """Bind a monotonic job deadline for all LLM invocations within the scope."""
    if deadline_monotonic is None:
        yield
        return
    tok = _JOB_DEADLINE_CTX.set(float(deadline_monotonic))
    try:
        yield
    finally:
        _JOB_DEADLINE_CTX.reset(tok)


def get_job_deadline() -> float | None:
    return _JOB_DEADLINE_CTX.get()


@dataclass(slots=True)
class LLMExecutionMetadata:
    """Metadata describing how an LLM request was routed and executed."""

    agent: str
    provider: str
    model: str
    estimated_input_tokens: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    remaining_budget: int | None
    rate_limit_wait_seconds: float
    retry_count: int
    fallback_used: bool
    fallback_from: str | None
    duration_ms: float
    estimated_cost_usd: float
    queue_wait_seconds: float = 0.0
    provider_duration_ms: float = 0.0
    repair_attempts: int = 0
    structured_output_failures: int = 0
    fallback_attempts: int = 0
    requested_model: str | None = None
    selected_model: str | None = None
    routing_reason: str = "initial_selection"
    candidate_rejections: list[dict[str, str]] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class LLMInvocationResult:
    """Validated structured output paired with warnings, token usage, and routing metadata."""

    parsed: Any
    warnings: list[str]
    usage: dict[str, int] | None
    metadata: LLMExecutionMetadata


class LLMManager:
    """Centralized LLM execution, routing, rate-limiting, retry, and fallback manager."""

    def __init__(
        self,
        *,
        router: ModelRouter | None = None,
        rate_limiter: DistributedLLMRateLimiter | None = None,
        circuit_breaker: LLMCircuitBreaker | None = None,
        retry_handler: RetryHandler | None = None,
        tracker: TokenTracker | None = None,
    ) -> None:
        self.rate_limiter = rate_limiter or distributed_llm_rate_limiter
        self.circuit_breaker = circuit_breaker or llm_circuit_breaker
        self.router = router or ModelRouter(
            rate_limiter=self.rate_limiter,
            circuit_breaker=self.circuit_breaker,
        )
        self.retry_handler = retry_handler or RetryHandler()
        self.tracker = tracker or token_tracker

    def get_provider(self, provider_name: str) -> BaseLLMProvider | None:
        return self.router.get_provider(provider_name)

    def get_chat_model(
        self,
        *,
        agent_name: str | None = None,
        provider_name: str | None = None,
        model_id: str | None = None,
        is_private_repo: bool = False,
        allowed_providers: Iterable[str] | None = None,
    ) -> Any:
        """Instantiate the top-priority configured LangChain chat model for an agent."""
        candidates, skipped = self.router.resolve_candidates(
            agent_name=agent_name,
            primary_provider=provider_name,
            primary_model=model_id,
            is_private_repo=is_private_repo,
            allowed_providers=allowed_providers,
        )
        if candidates:
            chosen = candidates[0]
            return chosen.provider.build_chat_model(chosen.model_id)

        # Preserve direct compatibility when explicit provider lacks health check/fallback
        chosen_prov = (provider_name or settings.LLM_PROVIDER or "groq").strip().lower()
        provider = self.router.get_provider(chosen_prov)
        if provider is None:
            raise ValueError(f"Unsupported LLM provider: {chosen_prov}")
        chosen_model = model_id or self.router.resolve_agent_primary_model(agent_name, chosen_prov)
        if is_private_repo and any(s.reason == "private_repo_unauthorized" for s in skipped):
            raise LLMPrivacyPolicyError(
                f"Provider '{chosen_prov}' is not authorized for private repository code."
            )
        return provider.build_chat_model(chosen_model)

    def get_model_spec(
        self,
        *,
        agent_name: str | None = None,
        provider_name: str | None = None,
        model_id: str | None = None,
    ) -> ModelSpec | None:
        chosen_prov = (provider_name or settings.LLM_PROVIDER or "groq").strip().lower()
        provider = self.router.get_provider(chosen_prov)
        if provider is None:
            return None
        chosen_model = model_id or self.router.resolve_agent_primary_model(agent_name, chosen_prov)
        return provider.get_model_spec(chosen_model)

    @staticmethod
    def estimate_prompt_tokens(
        prompt: ChatPromptTemplate,
        prompt_inputs: dict[str, Any],
    ) -> int:
        messages = prompt.format_messages(**prompt_inputs)
        combined = "\n".join(str(getattr(m, "content", "") or "") for m in messages)
        return estimate_tokens(combined) + 32

    @staticmethod
    def estimate_reservation_tokens(estimated_input: int, spec: ModelSpec) -> int:
        expected_output = min(spec.max_output_tokens, max(150, estimated_input // 5))
        return max(1, estimated_input + expected_output)

    def invoke_structured(
        self,
        prompt: ChatPromptTemplate,
        prompt_inputs: dict[str, Any],
        schema: type[T],
        *,
        agent_name: str = "GeneralReviewAgent",
        operation_name: str = "llm_call",
        primary_provider: str | None = None,
        primary_model: str | None = None,
        fallback_models: Iterable[str] | None = None,
        is_private_repo: bool = False,
        allowed_providers: Iterable[str] | None = None,
        max_retries: int | None = None,
        max_wait_seconds: float | None = None,
        timeout_seconds: float | None = None,
        job_deadline_monotonic: float | None = None,
    ) -> LLMInvocationResult:
        """Execute a structured LLM invocation with rate limiting, retries, and provider fallback."""
        overall_start = time.monotonic()
        est_input_tokens = self.estimate_prompt_tokens(prompt, prompt_inputs)

        candidates, skipped = self.router.resolve_candidates(
            agent_name=agent_name,
            primary_provider=primary_provider,
            primary_model=primary_model,
            fallback_models=fallback_models,
            require_structured_output=True,
            is_private_repo=is_private_repo,
            allowed_providers=allowed_providers,
            estimated_tokens=est_input_tokens,
        )

        if not candidates:
            if is_private_repo and any(s.reason == "private_repo_unauthorized" for s in skipped):
                raise LLMPrivacyPolicyError(
                    f"No authorized LLM providers available for private repository ({agent_name})."
                )
            skip_summary = ", ".join(f"{s.provider_name}/{s.model_id}:{s.reason}" for s in skipped)
            raise LLMAllProvidersExhaustedError(
                f"No eligible LLM providers available for {agent_name} ({skip_summary or 'none configured'}).",
                category=LLMErrorCategory.ALL_PROVIDERS_EXHAUSTED,
            )

        max_total_attempts = max(1, int(settings.LLM_MAX_TOTAL_ATTEMPTS))
        total_attempts_used = 0
        total_provider_calls = 0
        total_queue_wait_seconds = 0.0
        total_wait_seconds = 0.0
        total_provider_duration_ms = 0.0
        total_repair_attempts = 0
        total_structured_output_failures = 0
        fallback_attempts = 0
        requested_model = primary_model or self.router.resolve_agent_primary_model(
            agent_name,
            (primary_provider or settings.LLM_PROVIDER or "groq").strip().lower(),
        )
        routing_reason = (
            "capacity_aware_routing"
            if candidates and candidates[0].is_fallback
            else "initial_selection"
        )
        attempt_logs: list[dict[str, Any]] = []
        first_failed_route: str | None = None
        acc_input_tokens = 0
        acc_output_tokens = 0
        acc_total_tokens = 0
        acc_cost_usd = 0.0

        def _record_attempt_usage(spec: ModelSpec, usage_dict: dict[str, int] | None) -> None:
            nonlocal acc_input_tokens, acc_output_tokens, acc_total_tokens, acc_cost_usd
            if not usage_dict:
                return
            in_t = int(usage_dict.get("input_tokens") or usage_dict.get("prompt_tokens") or 0)
            out_t = int(usage_dict.get("output_tokens") or usage_dict.get("completion_tokens") or 0)
            tot_t = int(usage_dict.get("total_tokens") or (in_t + out_t))
            if in_t <= 0 and out_t <= 0 and tot_t <= 0:
                return
            acc_input_tokens += in_t
            acc_output_tokens += out_t
            acc_total_tokens += tot_t
            acc_cost_usd += compute_estimated_cost(spec, in_t, out_t)

        def _combined_usage() -> dict[str, int] | None:
            if acc_total_tokens <= 0 and acc_input_tokens <= 0 and acc_output_tokens <= 0:
                return None
            return {
                "input_tokens": acc_input_tokens,
                "output_tokens": acc_output_tokens,
                "total_tokens": acc_total_tokens,
            }

        per_call_timeout = float(timeout_seconds or settings.LLM_REQUEST_TIMEOUT_SECONDS)
        overall_deadline = overall_start + max(
            per_call_timeout,
            float(max_wait_seconds if max_wait_seconds is not None else settings.LLM_MAX_WAIT_SECONDS)
            + per_call_timeout,
        )
        effective_job_deadline = (
            job_deadline_monotonic
            if job_deadline_monotonic is not None
            else get_job_deadline()
        )
        if effective_job_deadline is not None:
            if effective_job_deadline <= overall_start:
                raise LLMQuotaWaitTimeoutError(
                    f"Remaining job deadline exhausted before {agent_name} invocation.",
                    category=LLMErrorCategory.TIMEOUT,
                )
            overall_deadline = min(overall_deadline, effective_job_deadline)

        usage_is_estimated = False
        for idx, cand in enumerate(candidates):
            remaining_attempts_budget = max_total_attempts - total_attempts_used
            if remaining_attempts_budget <= 0:
                break
            if time.monotonic() >= overall_deadline:
                break

            cb_ok, cb_reason = self.circuit_breaker.is_available(
                cand.provider_name,
                cand.model_id,
                credential_fp=cand.provider.credential_fingerprint(),
            )
            if not cb_ok:
                attempt_logs.append({
                    "provider": cand.provider_name,
                    "model": cand.model_id,
                    "category": cb_reason or "circuit_open",
                    "status_code": None,
                    "error": f"Skipped due to {cb_reason or 'circuit_open'}",
                })
                continue

            est_reserve = self.estimate_reservation_tokens(est_input_tokens, cand.spec)
            per_cand_retries = (
                max(0, int(settings.LLM_MAX_RETRIES))
                if max_retries is None
                else max(0, int(max_retries))
            )
            allowed_retries = min(per_cand_retries, max(0, remaining_attempts_budget - 1))

            last_reservation: RateLimitReservation | None = None
            last_classified: ClassifiedLLMError | None = None
            attempts_tracker: dict[str, int] = {"attempts": 0}
            has_more_fallbacks = settings.LLM_FALLBACK_ENABLED and (idx + 1 < len(candidates))
            configured_wait_cap = (
                float(settings.LLM_MAX_WAIT_SECONDS)
                if max_wait_seconds is None
                else float(max_wait_seconds)
            )
            effective_wait_cap = (
                min(
                    configured_wait_cap,
                    max(0.5, float(settings.LLM_RATE_LIMIT_FALLBACK_WAIT_THRESHOLD_SECONDS)),
                )
                if has_more_fallbacks
                else configured_wait_cap
            )

            def _single_attempt(
                cand=cand,
                est_reserve=est_reserve,
                effective_wait_cap=effective_wait_cap,
                attempts_tracker=attempts_tracker,
                first_failed=first_failed_route,
            ) -> tuple[Any, list[str], dict[str, int] | None]:
                nonlocal last_reservation, total_queue_wait_seconds, total_wait_seconds
                nonlocal total_provider_calls, total_provider_duration_ms, fallback_attempts
                nonlocal total_repair_attempts, total_structured_output_failures

                with self.rate_limiter.reserve(
                    cand.spec,
                    est_reserve,
                    max_wait_seconds=effective_wait_cap,
                    deadline=overall_deadline,
                ) as reservation:
                    last_reservation = reservation
                    total_queue_wait_seconds += reservation.queue_wait_seconds
                    total_wait_seconds += reservation.wait_seconds

                    call_diag: dict[str, int] = {}
                    response_headers: dict[str, str] = {}
                    provider_started = time.monotonic()
                    try:
                        if cand.is_fallback and (first_failed is not None or routing_reason == "capacity_aware_routing") and not attempts_tracker.get("fallback_started"):
                            fallback_attempts += 1
                            attempts_tracker["fallback_started"] = 1
                            if first_failed is not None:
                                prev_prov, _, prev_mod = first_failed.partition("/")
                            else:
                                prev_prov = (primary_provider or settings.LLM_PROVIDER or "groq").strip().lower()
                                prev_mod = requested_model
                            metrics_registry.record_llm_fallback(
                                agent=agent_name,
                                from_provider=prev_prov,
                                from_model=prev_mod,
                                to_provider=cand.provider_name,
                                to_model=cand.model_id,
                                reason=attempt_logs[-1]["category"] if attempt_logs else routing_reason,
                            )
                        invoke_kwargs: dict[str, Any] = {
                            "operation_name": f"{operation_name} ({cand.provider_name}/{cand.model_id})",
                            "max_output_tokens": cand.spec.max_output_tokens,
                            "timeout_seconds": timeout_seconds or cand.spec.timeout_seconds,
                        }
                        if supports_param(cand.provider.invoke_structured, "diagnostics_out"):
                            invoke_kwargs["diagnostics_out"] = call_diag
                        if supports_param(cand.provider.invoke_structured, "response_headers_out"):
                            invoke_kwargs["response_headers_out"] = response_headers

                        parsed, warnings, usage = cand.provider.invoke_structured(
                            cand.model_id,
                            prompt,
                            prompt_inputs,
                            schema,
                            **invoke_kwargs,
                        )
                        prov_elapsed = time.monotonic() - provider_started
                        total_provider_duration_ms += prov_elapsed * 1000.0
                        total_provider_calls += 1 + call_diag.get("json_mode_fallback_attempts", 0)
                        total_repair_attempts += call_diag.get("repair_attempts", 0)
                        total_structured_output_failures += call_diag.get(
                            "structured_output_failures", 0
                        )
                        if response_headers:
                            self.rate_limiter.observe_provider_headers(
                                cand.provider_name,
                                cand.spec.quota_scope,
                                response_headers,
                            )
                        nonlocal usage_is_estimated
                        attempt_usage = usage
                        if not attempt_usage and call_diag.get("usage_total_tokens", 0) > 0:
                            attempt_usage = {
                                "input_tokens": call_diag.get("usage_input_tokens", 0),
                                "output_tokens": call_diag.get("usage_output_tokens", 0),
                                "total_tokens": call_diag.get("usage_total_tokens", 0),
                            }
                        if call_diag.get("usage_is_estimated"):
                            usage_is_estimated = True
                        _record_attempt_usage(cand.spec, attempt_usage)
                        metrics_registry.record_llm_provider_duration(
                            provider=cand.provider_name,
                            model=cand.model_id,
                            duration_seconds=prov_elapsed,
                        )
                        actual_tot = int((attempt_usage or {}).get("total_tokens") or 0)
                        if actual_tot > 0:
                            self.rate_limiter.reconcile(reservation, actual_tokens=actual_tot)
                        else:
                            self.rate_limiter.reconcile(reservation, actual_tokens=est_input_tokens)
                        return parsed, warnings, attempt_usage
                    except Exception as call_exc:
                        if is_fatal_cancellation_error(call_exc):
                            self.rate_limiter.reconcile(reservation, refund=True)
                            raise
                        prov_elapsed = time.monotonic() - provider_started
                        total_provider_duration_ms += prov_elapsed * 1000.0
                        total_provider_calls += 1 + call_diag.get("json_mode_fallback_attempts", 0)
                        total_repair_attempts += call_diag.get("repair_attempts", 0)
                        total_structured_output_failures += call_diag.get(
                            "structured_output_failures", 0
                        )
                        err_resp = getattr(call_exc, "response", None)
                        err_headers = getattr(err_resp, "headers", None) if err_resp is not None else None
                        if err_headers:
                            self.rate_limiter.observe_provider_headers(
                                cand.provider_name,
                                cand.spec.quota_scope,
                                err_headers,
                            )
                        elif response_headers:
                            self.rate_limiter.observe_provider_headers(
                                cand.provider_name,
                                cand.spec.quota_scope,
                                response_headers,
                            )

                        err_usage = getattr(call_exc, "usage", None)
                        if not err_usage and call_diag.get("usage_total_tokens", 0) > 0:
                            err_usage = {
                                "input_tokens": call_diag.get("usage_input_tokens", 0),
                                "output_tokens": call_diag.get("usage_output_tokens", 0),
                                "total_tokens": call_diag.get("usage_total_tokens", 0),
                            }
                        _record_attempt_usage(cand.spec, err_usage)
                        err_tot = int((err_usage or {}).get("total_tokens") or 0)

                        classified_inner = classify_llm_error(
                            call_exc,
                            provider=cand.provider_name,
                            model=cand.model_id,
                        )
                        if classified_inner.category in {
                            LLMErrorCategory.AUTH_ERROR,
                            LLMErrorCategory.PERMISSION_DENIED,
                            LLMErrorCategory.NOT_FOUND,
                            LLMErrorCategory.BAD_REQUEST,
                        }:
                            self.rate_limiter.reconcile(reservation, refund=True)
                        elif classified_inner.category in {
                            LLMErrorCategory.SCHEMA_ERROR,
                            LLMErrorCategory.RESPONSE_ERROR,
                        }:
                            self.rate_limiter.reconcile(
                                reservation,
                                actual_tokens=err_tot if err_tot > 0 else est_input_tokens,
                            )
                        elif classified_inner.category == LLMErrorCategory.RATE_LIMIT:
                            metrics_registry.record_llm_429(
                                provider=cand.provider_name,
                                model=cand.model_id,
                            )
                            self.rate_limiter.reconcile(reservation, refund=True)
                        elif classified_inner.category in {
                            LLMErrorCategory.TIMEOUT,
                            LLMErrorCategory.UNAVAILABLE,
                            LLMErrorCategory.SERVER_ERROR,
                            LLMErrorCategory.DAILY_QUOTA_EXHAUSTED,
                        }:
                            if err_tot > 0:
                                self.rate_limiter.reconcile(reservation, actual_tokens=err_tot)
                            else:
                                self.rate_limiter.reconcile(reservation, refund=True)
                        raise

            def _on_rate_limit(delay: float, cand=cand) -> None:
                self.rate_limiter.set_cooldown(
                    cand.provider_name,
                    cand.spec.quota_scope,
                    delay,
                )

            def _on_classified(classified: ClassifiedLLMError) -> None:
                nonlocal last_classified
                last_classified = classified

            retry_max_delay = (
                effective_wait_cap
                if has_more_fallbacks
                else min(float(settings.LLM_RETRY_MAX_DELAY_SECONDS), configured_wait_cap)
            )
            try:
                (parsed, warnings, usage), outcome = self.retry_handler.execute(
                    _single_attempt,
                    provider=cand.provider_name,
                    model=cand.model_id,
                    operation_name=f"{agent_name}:{operation_name}",
                    max_retries=allowed_retries,
                    max_delay=retry_max_delay,
                    deadline_monotonic=overall_deadline,
                    on_rate_limit=_on_rate_limit,
                    on_classified_error=_on_classified,
                    attempts_out=attempts_tracker,
                )
                total_attempts_used += outcome.attempts
                total_wait_seconds += getattr(outcome, "rate_limit_sleep_seconds", 0.0)
                total_retry_count = max(0, total_provider_calls - 1)
                self.circuit_breaker.record_success(cand.provider_name, cand.model_id)

                duration_ms = (time.monotonic() - overall_start) * 1000.0
                fallback_used = fallback_attempts > 0
                combined_usage = _combined_usage() or usage
                in_tok = int((combined_usage or {}).get("input_tokens") or 0)
                out_tok = int((combined_usage or {}).get("output_tokens") or 0)
                tot_tok = int((combined_usage or {}).get("total_tokens") or (in_tok + out_tok))
                cost_override = acc_cost_usd if acc_total_tokens > 0 else None
                remaining_budget = (
                    last_reservation.remaining_tpm_budget
                    if last_reservation is not None
                    else None
                )

                prov_status = (
                    "error_recovered" if total_structured_output_failures > 0 else "ok"
                )
                u_source = (
                    "estimated"
                    if usage_is_estimated
                    else ("provider" if tot_tok > 0 else "unavailable")
                )
                record = self.tracker.record(
                    agent=agent_name,
                    provider=cand.provider_name,
                    model=cand.model_id,
                    spec=cand.spec,
                    estimated_input_tokens=est_input_tokens,
                    usage=combined_usage,
                    remaining_budget=remaining_budget,
                    queue_wait_seconds=total_queue_wait_seconds,
                    rate_limit_wait_seconds=total_wait_seconds,
                    provider_duration_ms=total_provider_duration_ms,
                    retry_count=total_retry_count,
                    repair_attempts=total_repair_attempts,
                    structured_output_failures=total_structured_output_failures,
                    fallback_attempts=fallback_attempts,
                    fallback_used=fallback_used,
                    fallback_from=first_failed_route,
                    duration_ms=duration_ms,
                    status="success",
                    cost_override_usd=cost_override,
                    provider_status=prov_status,
                    usage_source=u_source,
                )

                metadata = LLMExecutionMetadata(
                    agent=agent_name,
                    provider=cand.provider_name,
                    model=cand.model_id,
                    estimated_input_tokens=est_input_tokens,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=tot_tok,
                    remaining_budget=remaining_budget,
                    queue_wait_seconds=total_queue_wait_seconds,
                    rate_limit_wait_seconds=total_wait_seconds,
                    provider_duration_ms=total_provider_duration_ms,
                    retry_count=total_retry_count,
                    repair_attempts=total_repair_attempts,
                    structured_output_failures=total_structured_output_failures,
                    fallback_attempts=fallback_attempts,
                    fallback_used=fallback_used,
                    fallback_from=first_failed_route,
                    duration_ms=duration_ms,
                    estimated_cost_usd=record.estimated_cost_usd,
                    attempts=attempt_logs,
                    requested_model=requested_model,
                    selected_model=cand.model_id,
                    routing_reason=routing_reason,
                    candidate_rejections=[
                        {"provider": s.provider_name, "model": s.model_id, "reason": s.reason}
                        for s in skipped
                    ],
                )
                return LLMInvocationResult(
                    parsed=parsed,
                    warnings=warnings,
                    usage=combined_usage,
                    metadata=metadata,
                )

            except LLMConcurrencyTimeoutError as conc_exc:
                # Internal concurrency permit exhaustion is NOT a model/provider error.
                # Do not trip circuit breakers or exhaust every fallback model on the same semaphore.
                if "concurrency_global" in str(conc_exc):
                    duration_ms = (time.monotonic() - overall_start) * 1000.0
                    self.tracker.record(
                        agent=agent_name,
                        provider=cand.provider_name,
                        model=cand.model_id,
                        spec=cand.spec,
                        estimated_input_tokens=est_input_tokens,
                        usage=_combined_usage(),
                        remaining_budget=None,
                        queue_wait_seconds=total_queue_wait_seconds,
                        rate_limit_wait_seconds=total_wait_seconds,
                        provider_duration_ms=total_provider_duration_ms,
                        retry_count=max(0, total_provider_calls - 1),
                        repair_attempts=total_repair_attempts,
                        structured_output_failures=total_structured_output_failures,
                        fallback_attempts=fallback_attempts,
                        fallback_used=fallback_attempts > 0,
                        fallback_from=first_failed_route,
                        duration_ms=duration_ms,
                        status="failed",
                        cost_override_usd=acc_cost_usd if acc_total_tokens > 0 else None,
                        error_category="concurrency_timeout",
                    )
                    raise
                # Provider/model-scoped concurrency timeout can fall back to another provider/model without tripping CB.
                total_attempts_used += 1
                if first_failed_route is None:
                    first_failed_route = f"{cand.provider_name}/{cand.model_id}"
                attempt_logs.append({
                    "provider": cand.provider_name,
                    "model": cand.model_id,
                    "category": "concurrency_timeout",
                    "status_code": None,
                    "error": redact_secrets(str(conc_exc))[:300],
                })
                logger.warning(
                    "%s candidate %s/%s skipped (concurrency_timeout): %s",
                    agent_name,
                    cand.provider_name,
                    cand.model_id,
                    redact_secrets(str(conc_exc)),
                )
                continue

            except Exception as exc:
                if is_fatal_cancellation_error(exc):
                    raise
                classified = last_classified or classify_llm_error(
                    exc,
                    provider=cand.provider_name,
                    model=cand.model_id,
                )
                if isinstance(exc, LLMQuotaWaitTimeoutError):
                    total_attempts_used += 1
                else:
                    actual_cand_attempts = max(1, attempts_tracker.get("attempts", 1))
                    total_attempts_used += actual_cand_attempts

                if first_failed_route is None:
                    first_failed_route = f"{cand.provider_name}/{cand.model_id}"

                if classified.disable_credentials:
                    self.circuit_breaker.disable_credentials(
                        cand.provider_name,
                        cand.provider.credential_fingerprint(),
                        reason=classified.category.value,
                    )

                if classified.category == LLMErrorCategory.NOT_FOUND and hasattr(
                    cand.provider, "mark_model_unavailable"
                ):
                    cand.provider.mark_model_unavailable(cand.model_id, reason=str(exc)[:160])

                if classified.trip_circuit:
                    immediate_categories = {
                        LLMErrorCategory.AUTH_ERROR,
                        LLMErrorCategory.PERMISSION_DENIED,
                        LLMErrorCategory.NOT_FOUND,
                        LLMErrorCategory.DAILY_QUOTA_EXHAUSTED,
                    }
                    cb_cooldown = (
                        3600.0
                        if classified.category
                        in {
                            LLMErrorCategory.DAILY_QUOTA_EXHAUSTED,
                            LLMErrorCategory.NOT_FOUND,
                        }
                        else None
                    )
                    self.circuit_breaker.record_failure(
                        cand.provider_name,
                        cand.model_id,
                        trip_immediately=(classified.category in immediate_categories),
                        cooldown_seconds=cb_cooldown,
                        reason=classified.category.value,
                    )
                else:
                    self.circuit_breaker.record_failure(
                        cand.provider_name,
                        cand.model_id,
                        trip_immediately=False,
                        reason=classified.category.value,
                    )

                attempt_logs.append({
                    "provider": cand.provider_name,
                    "model": cand.model_id,
                    "category": classified.category.value,
                    "status_code": classified.status_code,
                    "error": redact_secrets(str(exc))[:300],
                })
                logger.warning(
                    "%s candidate %s/%s failed (%s): %s",
                    agent_name,
                    cand.provider_name,
                    cand.model_id,
                    classified.category.value,
                    redact_secrets(str(exc)),
                )

                if not classified.fallback_eligible:
                    duration_ms = (time.monotonic() - overall_start) * 1000.0
                    self.tracker.record(
                        agent=agent_name,
                        provider=cand.provider_name,
                        model=cand.model_id,
                        spec=cand.spec,
                        estimated_input_tokens=est_input_tokens,
                        usage=_combined_usage(),
                        remaining_budget=None,
                        queue_wait_seconds=total_queue_wait_seconds,
                        rate_limit_wait_seconds=total_wait_seconds,
                        provider_duration_ms=total_provider_duration_ms,
                        retry_count=max(0, total_provider_calls - 1),
                        repair_attempts=total_repair_attempts,
                        structured_output_failures=total_structured_output_failures,
                        fallback_attempts=fallback_attempts,
                        fallback_used=fallback_attempts > 0,
                        fallback_from=first_failed_route,
                        duration_ms=duration_ms,
                        status="failed",
                        cost_override_usd=acc_cost_usd if acc_total_tokens > 0 else None,
                        error_category=classified.category.value,
                    )
                    raise

        duration_ms = (time.monotonic() - overall_start) * 1000.0
        last_entry = attempt_logs[-1] if attempt_logs else {}
        self.tracker.record(
            agent=agent_name,
            provider=str(last_entry.get("provider") or "unknown"),
            model=str(last_entry.get("model") or "unknown"),
            spec=None,
            estimated_input_tokens=est_input_tokens,
            usage=_combined_usage(),
            remaining_budget=None,
            queue_wait_seconds=total_queue_wait_seconds,
            rate_limit_wait_seconds=total_wait_seconds,
            provider_duration_ms=total_provider_duration_ms,
            retry_count=max(0, total_provider_calls - 1),
            repair_attempts=total_repair_attempts,
            structured_output_failures=total_structured_output_failures,
            fallback_attempts=fallback_attempts,
            fallback_used=fallback_attempts > 0,
            fallback_from=first_failed_route,
            duration_ms=duration_ms,
            status="failed",
            cost_override_usd=acc_cost_usd if acc_total_tokens > 0 else None,
            error_category=str(last_entry.get("category") or LLMErrorCategory.ALL_PROVIDERS_EXHAUSTED.value),
        )
        summary = "; ".join(
            f"{a['provider']}/{a['model']} [{a['category']}]: {a['error']}"
            for a in attempt_logs
        )
        raise LLMAllProvidersExhaustedError(
            f"All eligible LLM providers/models failed for {agent_name}: {summary}",
            category=LLMErrorCategory.ALL_PROVIDERS_EXHAUSTED,
            attempts=attempt_logs,
        )

    async def ainvoke_structured(
        self,
        prompt: ChatPromptTemplate,
        prompt_inputs: dict[str, Any],
        schema: type[T],
        *,
        agent_name: str = "GeneralReviewAgent",
        operation_name: str = "llm_call",
        primary_provider: str | None = None,
        primary_model: str | None = None,
        fallback_models: Iterable[str] | None = None,
        is_private_repo: bool = False,
        allowed_providers: Iterable[str] | None = None,
        max_retries: int | None = None,
        max_wait_seconds: float | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMInvocationResult:
        """Async wrapper executing structured LLM invocation without blocking the event loop."""
        return await asyncio.to_thread(
            self.invoke_structured,
            prompt,
            prompt_inputs,
            schema,
            agent_name=agent_name,
            operation_name=operation_name,
            primary_provider=primary_provider,
            primary_model=primary_model,
            fallback_models=fallback_models,
            is_private_repo=is_private_repo,
            allowed_providers=allowed_providers,
            max_retries=max_retries,
            max_wait_seconds=max_wait_seconds,
            timeout_seconds=timeout_seconds,
        )


llm_manager = LLMManager()
