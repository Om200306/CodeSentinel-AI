from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from langchain_core.messages import BaseMessage
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from app.agents.token_budget import estimate_tokens
from app.config import settings
from app.core.metrics import metrics_registry
from app.core.security import redact_secrets
from app.services.llm.exceptions import (
    LLMEmptyResponseError,
    LLMInvalidJSONError,
    LLMParsingError,
    LLMRefusalError,
    LLMResponseError,
    LLMTruncatedResponseError,
    is_fatal_cancellation_error,
    is_invalid_schema_rejection,
)
from app.services.llm.structured_output import (
    build_json_mode_messages,
    build_strict_json_schema,
    extract_failed_generation_text,
    extract_finish_reason,
    extract_message_text,
    extract_reasoning_text,
    extract_refusal_text,
    extract_token_usage,
    is_json_validation_or_schema_error,
    parse_and_validate_json,
    supports_param,
    truncate_for_log,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


@dataclass(slots=True)
class ModelSpec:
    """Capabilities and quota limits for a specific provider model."""

    provider: str
    model_id: str
    context_window: int = 32768
    max_input_tokens: int = 4000
    max_output_tokens: int = 1500
    tpm_limit: int = 8000
    rpm_limit: int = 30
    tpd_limit: int | None = None
    rpd_limit: int | None = None
    safety_ratio: float = 1.0
    max_concurrency: int = 2
    timeout_seconds: float = 120.0
    supports_structured_output: bool = True
    supports_strict_json_schema: bool = True
    supports_json_mode: bool = True
    is_reasoning_model: bool = False
    reasoning_reserve_tokens: int = 0
    supports_temperature: bool = True
    default_temperature: float = 0.2
    quota_group: str | None = None
    cost_per_1k_input_usd: float = 0.0
    cost_per_1k_output_usd: float = 0.0

    @property
    def effective_tpm_limit(self) -> int:
        ratio = max(0.1, min(1.0, float(self.safety_ratio)))
        return max(500, int(self.tpm_limit * ratio))

    @property
    def effective_max_output_tokens(self) -> int:
        extra = max(0, int(self.reasoning_reserve_tokens)) if self.is_reasoning_model else 0
        return max(200, int(self.max_output_tokens) + extra)

    @property
    def quota_scope(self) -> str:
        return self.quota_group or self.model_id


def parse_model_limit_overrides() -> dict[str, dict[str, Any]]:
    """Parse optional JSON model overrides from settings.LLM_MODEL_LIMITS_JSON."""
    raw = (settings.LLM_MODEL_LIMITS_JSON or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}
    except json.JSONDecodeError:
        logger.warning("Ignoring invalid LLM_MODEL_LIMITS_JSON configuration.")
    return {}


def apply_model_spec_overrides(spec: ModelSpec) -> ModelSpec:
    """Apply configured JSON overrides to a ModelSpec without mutating defaults."""
    overrides = parse_model_limit_overrides()
    for key in (f"{spec.provider}:{spec.model_id}", spec.model_id):
        patch = overrides.get(key)
        if not patch:
            continue
        for field_name in (
            "context_window",
            "max_input_tokens",
            "max_output_tokens",
            "tpm_limit",
            "rpm_limit",
            "tpd_limit",
            "rpd_limit",
            "safety_ratio",
            "max_concurrency",
            "timeout_seconds",
            "supports_structured_output",
            "supports_strict_json_schema",
            "supports_json_mode",
            "is_reasoning_model",
            "reasoning_reserve_tokens",
            "supports_temperature",
            "default_temperature",
            "quota_group",
            "cost_per_1k_input_usd",
            "cost_per_1k_output_usd",
        ):
            if field_name in patch and patch[field_name] is not None:
                setattr(spec, field_name, patch[field_name])
    return spec


def inspect_raw_message(
    raw_output: Any,
    operation_name: str,
) -> dict[str, int] | None:
    """Inspect a LangChain AIMessage for diagnostics, refusal, truncation, or empty output."""
    response_type = type(raw_output).__name__
    content_text = extract_message_text(raw_output)
    finish_reason = extract_finish_reason(raw_output)
    usage = extract_token_usage(raw_output)
    reasoning_text = extract_reasoning_text(raw_output)
    refusal_text = extract_refusal_text(raw_output)

    logger.debug(
        "%s response diagnostics: type=%s finish_reason=%s content_chars=%d "
        "has_reasoning=%s reasoning_chars=%d usage=%s content_preview=%s",
        operation_name,
        response_type,
        finish_reason,
        len(content_text),
        bool(reasoning_text),
        len(reasoning_text or ""),
        usage,
        redact_secrets(truncate_for_log(content_text)),
    )

    if refusal_text or (finish_reason and finish_reason.lower() == "content_filter"):
        raise LLMRefusalError(
            f"LLM refused request (finish_reason={finish_reason}): "
            f"{refusal_text or redact_secrets(truncate_for_log(content_text))}"
        )

    if not content_text.strip():
        if finish_reason and finish_reason.lower() == "length":
            raise LLMTruncatedResponseError(
                "LLM response truncated (finish_reason=length) before generating content"
            )
        raise LLMEmptyResponseError(
            f"LLM returned empty response (finish_reason={finish_reason})"
        )

    return usage


def _is_unsupported_json_schema_capability_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        m in msg
        for m in (
            "does not support json_schema",
            "does not support response_format",
            "json_schema is not supported",
            "unsupported response_format",
        )
    )


def _accumulate_usage_into_diag(
    diagnostics_out: dict[str, int] | None,
    usage: dict[str, int] | None,
) -> dict[str, int] | None:
    if diagnostics_out is None:
        return usage
    if usage:
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
        diagnostics_out["usage_input_tokens"] = diagnostics_out.get("usage_input_tokens", 0) + in_tok
        diagnostics_out["usage_output_tokens"] = diagnostics_out.get("usage_output_tokens", 0) + out_tok
        diagnostics_out["usage_total_tokens"] = diagnostics_out.get("usage_total_tokens", 0) + tot_tok
    if diagnostics_out.get("usage_total_tokens", 0) > 0:
        return {
            "input_tokens": diagnostics_out.get("usage_input_tokens", 0),
            "output_tokens": diagnostics_out.get("usage_output_tokens", 0),
            "total_tokens": diagnostics_out.get("usage_total_tokens", 0),
        }
    return usage


def build_header_capturing_httpx_client(
    response_headers_out: dict[str, str] | None,
    *,
    timeout_seconds: float,
) -> httpx.Client | None:
    """Create an httpx.Client that records HTTP response headers for rate-limit observation."""
    if response_headers_out is None:
        return None

    def _on_response(response: httpx.Response) -> None:
        for k, v in response.headers.items():
            response_headers_out[str(k).lower()] = str(v)

    return httpx.Client(
        timeout=max(5.0, float(timeout_seconds)),
        event_hooks={"response": [_on_response]},
    )


def _extract_error_usage_dict(exc: Exception, *, failed_gen: str | None, prompt_tokens_hint: int) -> tuple[dict[str, int] | None, bool]:
    """Extract provider usage from error payload or compute a conservative token estimate."""
    for source in (getattr(exc, "usage", None), getattr(exc, "body", None)):
        if isinstance(source, dict):
            u_obj = source.get("usage") if isinstance(source.get("usage"), dict) else source
            in_t = int(u_obj.get("input_tokens") or u_obj.get("prompt_tokens") or 0)
            out_t = int(u_obj.get("output_tokens") or u_obj.get("completion_tokens") or 0)
            tot_t = int(u_obj.get("total_tokens") or (in_t + out_t))
            if tot_t > 0:
                return {"input_tokens": in_t, "output_tokens": out_t, "total_tokens": tot_t}, False

    est_in = max(0, int(prompt_tokens_hint))
    est_out = estimate_tokens(failed_gen) if failed_gen else 0
    if est_in > 0 or est_out > 0:
        return {
            "input_tokens": est_in,
            "output_tokens": est_out,
            "total_tokens": est_in + est_out,
        }, True
    return None, False


def _attempt_failed_generation_recovery(
    exc: Exception,
    schema: type[T],
    *,
    operation_name: str,
    provider_name: str,
    model_name: str,
    diagnostics_out: dict[str, int] | None,
    prompt_tokens_hint: int = 0,
) -> tuple[T, list[str], dict[str, int] | None] | None:
    if diagnostics_out is not None:
        diagnostics_out["structured_output_failures"] = (
            diagnostics_out.get("structured_output_failures", 0) + 1
        )
    metrics_registry.record_llm_structured_output_failure(
        provider=provider_name,
        model=model_name,
        error_type="json_validate_failed",
    )

    failed_gen = extract_failed_generation_text(exc)
    err_usage, is_estimated = _extract_error_usage_dict(
        exc,
        failed_gen=failed_gen,
        prompt_tokens_hint=prompt_tokens_hint,
    )
    if err_usage is not None and not is_estimated:
        _accumulate_usage_into_diag(diagnostics_out, err_usage)

    logger.warning(
        "%s structured output validation error: %s | raw_preview=%s",
        operation_name,
        redact_secrets(str(exc)),
        redact_secrets(truncate_for_log(failed_gen)),
    )
    if not failed_gen:
        return None

    if diagnostics_out is not None:
        diagnostics_out["repair_attempts"] = diagnostics_out.get("repair_attempts", 0) + 1
    try:
        validated, warnings = parse_and_validate_json(failed_gen, schema)
        if err_usage is not None and is_estimated:
            if diagnostics_out is not None:
                diagnostics_out["usage_is_estimated"] = 1
            _accumulate_usage_into_diag(diagnostics_out, err_usage)
        metrics_registry.record_llm_json_repair(
            provider=provider_name,
            model=model_name,
            outcome="succeeded",
        )
        return validated, warnings, _accumulate_usage_into_diag(diagnostics_out, None)
    except Exception as rec_exc:  # noqa: BLE001
        metrics_registry.record_llm_json_repair(
            provider=provider_name,
            model=model_name,
            outcome="failed",
        )
        logger.debug("failed_generation recovery ignored: %s", redact_secrets(str(rec_exc)))
        return None


def invoke_langchain_structured_once(
    llm: Any,
    prompt: ChatPromptTemplate,
    prompt_inputs: dict[str, Any],
    schema: type[T],
    *,
    operation_name: str,
    use_strict_schema: bool = False,
    supports_json_mode: bool = False,
    provider_name: str = "unknown",
    model_name: str = "unknown",
    diagnostics_out: dict[str, int] | None = None,
) -> tuple[T, list[str], dict[str, int] | None]:
    """Execute one structured-output attempt against a LangChain chat model."""
    if not use_strict_schema and supports_json_mode and callable(getattr(llm, "invoke", None)):
        return _invoke_raw_json_once(
            llm,
            prompt,
            prompt_inputs,
            schema,
            operation_name=operation_name,
            supports_json_mode=True,
            provider_name=provider_name,
            model_name=model_name,
            diagnostics_out=diagnostics_out,
        )

    kwargs: dict[str, Any] = {}
    target_schema: type[BaseModel] | dict[str, Any] = schema

    if supports_param(llm.with_structured_output, "method"):
        kwargs["method"] = "json_schema"
    if supports_param(llm.with_structured_output, "strict"):
        kwargs["strict"] = True
    use_include_raw = supports_param(llm.with_structured_output, "include_raw")
    if use_include_raw:
        kwargs["include_raw"] = True

    if use_strict_schema:
        target_schema = build_strict_json_schema(schema)

    structured_llm = (
        llm.with_structured_output(target_schema, **kwargs)
        if kwargs
        else llm.with_structured_output(target_schema)
    )
    chain = prompt | structured_llm

    try:
        formatted_msgs = prompt.format_messages(**prompt_inputs)
        prompt_tokens_hint = estimate_tokens(
            "\n".join(str(getattr(m, "content", "") or "") for m in formatted_msgs)
        ) + 32
    except Exception:  # noqa: BLE001
        prompt_tokens_hint = 0

    try:
        result = chain.invoke(prompt_inputs)
    except Exception as exc:
        if is_fatal_cancellation_error(exc):
            raise
        if _is_unsupported_json_schema_capability_error(exc) and callable(getattr(llm, "invoke", None)):
            if diagnostics_out is not None:
                diagnostics_out["json_mode_fallback_attempts"] = (
                    diagnostics_out.get("json_mode_fallback_attempts", 0) + 1
                )
            return _invoke_raw_json_once(
                llm,
                prompt,
                prompt_inputs,
                schema,
                operation_name=operation_name,
                supports_json_mode=supports_json_mode,
                provider_name=provider_name,
                model_name=model_name,
                diagnostics_out=diagnostics_out,
            )
        if is_invalid_schema_rejection(exc):
            raise
        if not is_json_validation_or_schema_error(exc):
            raise

        recovered = _attempt_failed_generation_recovery(
            exc,
            schema,
            operation_name=operation_name,
            provider_name=provider_name,
            model_name=model_name,
            diagnostics_out=diagnostics_out,
            prompt_tokens_hint=prompt_tokens_hint,
        )
        if recovered is not None:
            return recovered

        if "max completion tokens reached" in str(exc).lower():
            raise

        if callable(getattr(llm, "invoke", None)):
            if diagnostics_out is not None:
                diagnostics_out["json_mode_fallback_attempts"] = (
                    diagnostics_out.get("json_mode_fallback_attempts", 0) + 1
                )
            return _invoke_raw_json_once(
                llm,
                prompt,
                prompt_inputs,
                schema,
                operation_name=operation_name,
                supports_json_mode=supports_json_mode,
                provider_name=provider_name,
                model_name=model_name,
                diagnostics_out=diagnostics_out,
            )
        raise

    if use_include_raw and isinstance(result, dict) and "raw" in result:
        raw_msg = result.get("raw")
        parsed_obj = result.get("parsed")
        parsing_err = result.get("parsing_error")
        if raw_msg is None:
            raise LLMEmptyResponseError("LLM returned empty structured output")
        usage = inspect_raw_message(raw_msg, operation_name)
        combined_usage = _accumulate_usage_into_diag(diagnostics_out, usage)
        if parsed_obj is not None and parsing_err is None:
            try:
                validated, warnings = parse_and_validate_json(parsed_obj, schema)
                if warnings and diagnostics_out is not None:
                    diagnostics_out["repair_attempts"] = diagnostics_out.get("repair_attempts", 0) + 1
                return validated, warnings, combined_usage
            except LLMResponseError as val_exc:
                val_exc.usage = combined_usage
                raise

        if parsing_err is not None:
            if diagnostics_out is not None:
                diagnostics_out["structured_output_failures"] = (
                    diagnostics_out.get("structured_output_failures", 0) + 1
                )
            metrics_registry.record_llm_structured_output_failure(
                provider=provider_name,
                model=model_name,
                error_type="parsing_error",
            )
        try:
            validated, warnings = parse_and_validate_json(raw_msg, schema)
            if warnings and diagnostics_out is not None:
                diagnostics_out["repair_attempts"] = diagnostics_out.get("repair_attempts", 0) + 1
                metrics_registry.record_llm_json_repair(
                    provider=provider_name,
                    model=model_name,
                    outcome="succeeded",
                )
            return validated, warnings, combined_usage
        except LLMResponseError as parse_exc:
            parse_exc.usage = combined_usage
            if parsing_err is not None:
                metrics_registry.record_llm_json_repair(
                    provider=provider_name,
                    model=model_name,
                    outcome="failed",
                )
            if callable(getattr(llm, "invoke", None)):
                if diagnostics_out is not None:
                    diagnostics_out["json_mode_fallback_attempts"] = (
                        diagnostics_out.get("json_mode_fallback_attempts", 0) + 1
                    )
                return _invoke_raw_json_once(
                    llm,
                    prompt,
                    prompt_inputs,
                    schema,
                    operation_name=operation_name,
                    supports_json_mode=supports_json_mode,
                    provider_name=provider_name,
                    model_name=model_name,
                    diagnostics_out=diagnostics_out,
                )
            raise

    if result is None:
        if callable(getattr(llm, "invoke", None)):
            if diagnostics_out is not None:
                diagnostics_out["json_mode_fallback_attempts"] = (
                    diagnostics_out.get("json_mode_fallback_attempts", 0) + 1
                )
            return _invoke_raw_json_once(
                llm,
                prompt,
                prompt_inputs,
                schema,
                operation_name=operation_name,
                supports_json_mode=supports_json_mode,
                provider_name=provider_name,
                model_name=model_name,
                diagnostics_out=diagnostics_out,
            )
        raise LLMEmptyResponseError("LLM returned empty structured output")

    usage = extract_token_usage(result)
    if isinstance(result, BaseMessage):
        usage = inspect_raw_message(result, operation_name)
    combined_usage = _accumulate_usage_into_diag(diagnostics_out, usage)
    try:
        validated, warnings = parse_and_validate_json(result, schema)
    except LLMResponseError as val_exc:
        val_exc.usage = combined_usage
        raise
    if warnings and diagnostics_out is not None:
        diagnostics_out["repair_attempts"] = diagnostics_out.get("repair_attempts", 0) + 1
    return validated, warnings, combined_usage


def _invoke_raw_json_once(
    llm: Any,
    prompt: ChatPromptTemplate,
    prompt_inputs: dict[str, Any],
    schema: type[T],
    *,
    operation_name: str,
    supports_json_mode: bool,
    provider_name: str = "unknown",
    model_name: str = "unknown",
    diagnostics_out: dict[str, int] | None = None,
) -> tuple[T, list[str], dict[str, int] | None]:
    messages = build_json_mode_messages(prompt, prompt_inputs, schema)
    try:
        if supports_json_mode and callable(getattr(llm, "bind", None)):
            json_mode_llm = llm.bind(response_format={"type": "json_object"})
            raw_response = json_mode_llm.invoke(messages)
        else:
            raw_response = llm.invoke(messages)
    except Exception as exc:
        if is_fatal_cancellation_error(exc):
            raise
        if is_invalid_schema_rejection(exc):
            raise
        if not is_json_validation_or_schema_error(exc):
            raise
        recovered = _attempt_failed_generation_recovery(
            exc,
            schema,
            operation_name=f"{operation_name} (json fallback)",
            provider_name=provider_name,
            model_name=model_name,
            diagnostics_out=diagnostics_out,
        )
        if recovered is not None:
            return recovered
        raise LLMParsingError(
            f"JSON-mode structured output failed validation: {redact_secrets(str(exc))}"
        ) from exc

    if raw_response is None:
        raise LLMEmptyResponseError("LLM returned empty structured output")
    usage = inspect_raw_message(raw_response, f"{operation_name} (json fallback)")
    combined_usage = _accumulate_usage_into_diag(diagnostics_out, usage)
    try:
        validated, warnings = parse_and_validate_json(raw_response, schema)
    except LLMResponseError as val_exc:
        val_exc.usage = combined_usage
        if diagnostics_out is not None:
            diagnostics_out["structured_output_failures"] = (
                diagnostics_out.get("structured_output_failures", 0) + 1
            )
        metrics_registry.record_llm_structured_output_failure(
            provider=provider_name,
            model=model_name,
            error_type="json_validation_error",
        )
        raise
    except Exception as val_exc:
        if diagnostics_out is not None:
            diagnostics_out["structured_output_failures"] = (
                diagnostics_out.get("structured_output_failures", 0) + 1
            )
        metrics_registry.record_llm_structured_output_failure(
            provider=provider_name,
            model=model_name,
            error_type="json_validation_error",
        )
        raise LLMInvalidJSONError(
            f"JSON fallback validation failed: {redact_secrets(str(val_exc))}",
            usage=combined_usage,
        ) from val_exc
    if warnings and diagnostics_out is not None:
        diagnostics_out["repair_attempts"] = diagnostics_out.get("repair_attempts", 0) + 1
        metrics_registry.record_llm_json_repair(
            provider=provider_name,
            model=model_name,
            outcome="succeeded",
        )
    return validated, warnings, combined_usage


class BaseLLMProvider(ABC):
    """Abstract base adapter for chat LLM providers."""

    provider_name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if the provider has valid credentials/configuration."""

    def credential_fingerprint(self) -> str:
        """Return a non-secret hash identifying active credentials for circuit scoping."""
        return hashlib.sha256(self.provider_name.encode("utf-8")).hexdigest()[:12]

    @abstractmethod
    def known_models(self) -> tuple[str, ...]:
        """Return model identifiers supported/known by this provider."""

    def fallback_models(self, current_model: str | None = None) -> tuple[str, ...]:
        """Return optional provider-local fallback model identifiers in priority order."""
        return ()

    @abstractmethod
    def get_model_spec(self, model_id: str) -> ModelSpec:
        """Return capability and quota specification for a model."""

    def validate_model(self, model_id: str) -> tuple[bool, str | None]:
        """Validate whether a model is supported and available for this provider."""
        if not model_id or not model_id.strip():
            return False, "Model identifier is empty."
        return True, None

    @abstractmethod
    def build_chat_model(
        self,
        model_id: str,
        *,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> Any:
        """Instantiate a LangChain-compatible chat model for direct compatibility."""

    @abstractmethod
    def invoke_structured(
        self,
        model_id: str,
        prompt: ChatPromptTemplate,
        prompt_inputs: dict[str, Any],
        schema: type[T],
        *,
        operation_name: str,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
        diagnostics_out: dict[str, int] | None = None,
    ) -> tuple[T, list[str], dict[str, int] | None]:
        """Execute a single structured-output request synchronously."""

    async def ainvoke_structured(
        self,
        model_id: str,
        prompt: ChatPromptTemplate,
        prompt_inputs: dict[str, Any],
        schema: type[T],
        *,
        operation_name: str,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> tuple[T, list[str], dict[str, int] | None]:
        """Execute a single structured-output request asynchronously."""
        return await asyncio.to_thread(
            self.invoke_structured,
            model_id,
            prompt,
            prompt_inputs,
            schema,
            operation_name=operation_name,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
