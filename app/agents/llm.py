from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from typing import Any, TypeVar

from langchain_core.messages import BaseMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_groq import ChatGroq
from pydantic import BaseModel

from app.agents.token_budget import (
    invoke_with_retry,
    llm_rate_limiter,
    truncate_for_log,
)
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
from app.services.llm.manager import LLMExecutionMetadata, llm_manager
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
    validate_strict_json_schema,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

__all__ = [
    "LLMEmptyResponseError",
    "LLMExecutionMetadata",
    "LLMInvalidJSONError",
    "LLMParsingError",
    "LLMRefusalError",
    "LLMResponseError",
    "LLMTruncatedResponseError",
    "build_strict_json_schema",
    "extract_token_usage",
    "get_llm",
    "get_structured_llm",
    "invoke_structured_with_fallback",
    "invoke_with_llm_manager",
    "parse_and_validate_json",
    "validate_strict_json_schema",
]


def get_llm(
    *,
    agent_name: str | None = None,
    provider_name: str | None = None,
    model_id: str | None = None,
) -> Any:
    """Instantiate the configured chat LLM provider via centralized LLMManager."""
    return llm_manager.get_chat_model(
        agent_name=agent_name,
        provider_name=provider_name,
        model_id=model_id,
    )


def get_structured_llm(
    llm: Any,
    schema: type[BaseModel],
    *,
    include_raw: bool = False,
):
    """Wrap an LLM with structured output using Groq native strict JSON schema when supported."""
    kwargs: dict[str, Any] = {}
    target_schema: type[BaseModel] | dict[str, Any] = schema

    if supports_param(llm.with_structured_output, "method"):
        kwargs["method"] = "json_schema"
    if supports_param(llm.with_structured_output, "strict"):
        kwargs["strict"] = True
    if include_raw and supports_param(llm.with_structured_output, "include_raw"):
        kwargs["include_raw"] = True

    if isinstance(llm, ChatGroq):
        target_schema = build_strict_json_schema(schema)

    if kwargs:
        return llm.with_structured_output(target_schema, **kwargs)
    return llm.with_structured_output(target_schema)


def _inspect_and_log_raw_message(
    raw_output: Any,
    operation_name: str,
) -> dict[str, int] | None:
    """Log response diagnostics and detect empty/truncated/refusal responses early."""
    response_type = type(raw_output).__name__
    content_text = extract_message_text(raw_output)
    finish_reason = extract_finish_reason(raw_output)
    usage = extract_token_usage(raw_output)
    reasoning_text = extract_reasoning_text(raw_output)
    refusal_text = extract_refusal_text(raw_output)

    logger.info(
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

    if usage and usage.get("total_tokens"):
        llm_rate_limiter.record_token_usage(usage["total_tokens"])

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


def _can_invoke_raw_llm(llm: Any) -> bool:
    return callable(getattr(llm, "invoke", None))


def _invoke_raw_json_fallback(
    llm: Any,
    prompt: ChatPromptTemplate,
    prompt_inputs: dict[str, Any],
    schema: type[T],
    *,
    operation_name: str,
) -> tuple[T, list[str], dict[str, int] | None]:
    """Fallback once to json_mode (on ChatGroq) or raw invoke + strict Pydantic validation."""
    if callable(getattr(llm, "bind", None)) and isinstance(llm, ChatGroq):
        messages = build_json_mode_messages(prompt, prompt_inputs, schema)
        json_mode_llm = llm.bind(response_format={"type": "json_object"})
        raw_response = invoke_with_retry(
            lambda: json_mode_llm.invoke(messages),
            operation_name=f"{operation_name} (json_mode fallback)",
        )
    else:
        messages = prompt.format_messages(**prompt_inputs)
        raw_response = invoke_with_retry(
            lambda: llm.invoke(messages),
            operation_name=f"{operation_name} (raw fallback)",
        )

    if raw_response is None:
        raise LLMEmptyResponseError("LLM returned empty structured output")

    usage = _inspect_and_log_raw_message(raw_response, f"{operation_name} (fallback)")
    try:
        validated, warnings = parse_and_validate_json(raw_response, schema)
        return validated, warnings, usage
    except Exception as exc:
        logger.error(
            "%s raw JSON validation failed: %s | raw_preview=%s",
            operation_name,
            exc,
            redact_secrets(truncate_for_log(extract_message_text(raw_response))),
        )
        raise


def _resolve_llm_model_label(llm: Any) -> str:
    return str(
        getattr(llm, "model_name", None)
        or getattr(llm, "model", None)
        or settings.LLM_MODEL
        or "unknown"
    )


def invoke_with_llm_manager(
    prompt: ChatPromptTemplate,
    prompt_inputs: dict[str, Any],
    schema: type[T],
    *,
    agent_name: str = "GeneralReviewAgent",
    operation_name: str = "llm_call",
    is_private_repo: bool = False,
    allowed_providers: Iterable[str] | None = None,
) -> tuple[T, list[str], dict[str, int] | None, LLMExecutionMetadata]:
    """Execute structured LLM invocation via centralized LLMManager and return metadata."""
    res = llm_manager.invoke_structured(
        prompt,
        prompt_inputs,
        schema,
        agent_name=agent_name,
        operation_name=operation_name,
        is_private_repo=is_private_repo,
        allowed_providers=allowed_providers,
    )
    return res.parsed, res.warnings, res.usage, res.metadata


def invoke_structured_with_fallback(
    llm: Any,
    prompt: ChatPromptTemplate,
    prompt_inputs: dict[str, Any],
    schema: type[T],
    *,
    operation_name: str,
    agent_name: str | None = None,
    is_private_repo: bool = False,
    allowed_providers: Iterable[str] | None = None,
) -> tuple[T, list[str], dict[str, int] | None]:
    """Invoke structured LLM using centralized LLMManager (when llm is None) or a direct LLM instance."""
    if llm is None:
        res = llm_manager.invoke_structured(
            prompt,
            prompt_inputs,
            schema,
            agent_name=agent_name or "GeneralReviewAgent",
            operation_name=operation_name,
            is_private_repo=is_private_repo,
            allowed_providers=allowed_providers,
        )
        return res.parsed, res.warnings, res.usage

    started = time.monotonic()
    provider_label = settings.LLM_PROVIDER.lower()
    model_label = _resolve_llm_model_label(llm)
    try:
        validated, warnings, usage = _invoke_structured_with_fallback_inner(
            llm,
            prompt,
            prompt_inputs,
            schema,
            operation_name=operation_name,
        )
        metrics_registry.record_llm_call(
            provider=provider_label,
            model=model_label,
            duration_seconds=time.monotonic() - started,
            ok=True,
            usage=usage,
        )
        return validated, warnings, usage
    except Exception:
        metrics_registry.record_llm_call(
            provider=provider_label,
            model=model_label,
            duration_seconds=time.monotonic() - started,
            ok=False,
            usage=None,
        )
        raise


def _invoke_structured_with_fallback_inner(
    llm: Any,
    prompt: ChatPromptTemplate,
    prompt_inputs: dict[str, Any],
    schema: type[T],
    *,
    operation_name: str,
) -> tuple[T, list[str], dict[str, int] | None]:
    use_include_raw = supports_param(llm.with_structured_output, "include_raw")
    structured_llm = get_structured_llm(llm, schema, include_raw=use_include_raw)
    chain = prompt | structured_llm

    try:
        result = invoke_with_retry(
            lambda: chain.invoke(prompt_inputs),
            operation_name=operation_name,
        )
    except Exception as exc:
        if is_fatal_cancellation_error(exc):
            raise
        if is_invalid_schema_rejection(exc):
            logger.error("%s schema rejected by provider (no retry): %s", operation_name, exc)
            raise

        if not is_json_validation_or_schema_error(exc):
            raise

        failed_gen = extract_failed_generation_text(exc)
        logger.warning(
            "%s structured output validation error: %s | raw_preview=%s",
            operation_name,
            exc,
            redact_secrets(truncate_for_log(failed_gen)),
        )

        if failed_gen:
            try:
                validated, warnings = parse_and_validate_json(failed_gen, schema)
                logger.info(
                    "%s recovered valid %s from failed_generation payload",
                    operation_name,
                    schema.__name__,
                )
                return validated, warnings, None
            except Exception as recovery_exc:  # noqa: BLE001
                logger.warning(
                    "%s failed_generation recovery failed: %s",
                    operation_name,
                    recovery_exc,
                )

        if _can_invoke_raw_llm(llm):
            return _invoke_raw_json_fallback(
                llm,
                prompt,
                prompt_inputs,
                schema,
                operation_name=operation_name,
            )
        raise

    if use_include_raw and isinstance(result, dict) and "raw" in result:
        raw_msg = result.get("raw")
        parsed_obj = result.get("parsed")
        parsing_err = result.get("parsing_error")

        if raw_msg is None:
            raise LLMEmptyResponseError("LLM returned empty structured output")

        usage = _inspect_and_log_raw_message(raw_msg, operation_name)

        if parsed_obj is not None and parsing_err is None:
            validated, warnings = parse_and_validate_json(parsed_obj, schema)
            return validated, warnings, usage

        if parsing_err is not None:
            logger.warning(
                "%s structured parser error (%s); attempting strict JSON parse on raw content",
                operation_name,
                parsing_err,
            )
        validated, warnings = parse_and_validate_json(raw_msg, schema)
        return validated, warnings, usage

    if result is None:
        if _can_invoke_raw_llm(llm):
            logger.warning(
                "%s returned None from structured output; attempting raw JSON fallback",
                operation_name,
            )
            return _invoke_raw_json_fallback(
                llm,
                prompt,
                prompt_inputs,
                schema,
                operation_name=operation_name,
            )
        raise LLMEmptyResponseError("LLM returned empty structured output")

    usage = extract_token_usage(result)
    if isinstance(result, BaseMessage):
        usage = _inspect_and_log_raw_message(result, operation_name)
    validated, warnings = parse_and_validate_json(result, schema)
    return validated, warnings, usage
