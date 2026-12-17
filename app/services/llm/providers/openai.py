from __future__ import annotations

import hashlib
from typing import Any, TypeVar

import httpx
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from app.config import settings
from app.services.llm.providers.base import (
    BaseLLMProvider,
    ModelSpec,
    apply_model_spec_overrides,
    build_header_capturing_httpx_client,
    invoke_langchain_structured_once,
)
from app.services.llm.structured_output import supports_param

T = TypeVar("T", bound=BaseModel)

_OPENAI_MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "gpt-4o-mini": {
        "context_window": 128000,
        "max_input_tokens": 12000,
        "max_output_tokens": 4000,
        "tpm_limit": 200000,
        "rpm_limit": 500,
        "supports_strict_json_schema": True,
        "cost_per_1k_input_usd": 0.00015,
        "cost_per_1k_output_usd": 0.0006,
    },
    "gpt-4o": {
        "context_window": 128000,
        "max_input_tokens": 16000,
        "max_output_tokens": 4000,
        "tpm_limit": 150000,
        "rpm_limit": 500,
        "supports_strict_json_schema": True,
        "cost_per_1k_input_usd": 0.0025,
        "cost_per_1k_output_usd": 0.01,
    },
    "gpt-4.1-mini": {
        "context_window": 1000000,
        "max_input_tokens": 16000,
        "max_output_tokens": 4000,
        "tpm_limit": 200000,
        "rpm_limit": 500,
        "supports_strict_json_schema": True,
        "cost_per_1k_input_usd": 0.0004,
        "cost_per_1k_output_usd": 0.0016,
    },
    "gpt-4.1": {
        "context_window": 1000000,
        "max_input_tokens": 16000,
        "max_output_tokens": 4000,
        "tpm_limit": 150000,
        "rpm_limit": 500,
        "supports_strict_json_schema": True,
        "cost_per_1k_input_usd": 0.002,
        "cost_per_1k_output_usd": 0.008,
    },
    "o3-mini": {
        "context_window": 200000,
        "max_input_tokens": 12000,
        "max_output_tokens": 4000,
        "tpm_limit": 150000,
        "rpm_limit": 500,
        "supports_strict_json_schema": True,
        "is_reasoning_model": True,
        "reasoning_reserve_tokens": 1500,
        "supports_temperature": False,
        "cost_per_1k_input_usd": 0.0011,
        "cost_per_1k_output_usd": 0.0044,
    },
    "o4-mini": {
        "context_window": 200000,
        "max_input_tokens": 12000,
        "max_output_tokens": 4000,
        "tpm_limit": 150000,
        "rpm_limit": 500,
        "supports_strict_json_schema": True,
        "is_reasoning_model": True,
        "reasoning_reserve_tokens": 1500,
        "supports_temperature": False,
        "cost_per_1k_input_usd": 0.0011,
        "cost_per_1k_output_usd": 0.0044,
    },
}


def _looks_like_openai_reasoning(model_id: str) -> bool:
    low = model_id.strip().lower()
    return low.startswith(("o1", "o3", "o4", "gpt-5"))


class OpenAIProvider(BaseLLMProvider):
    """OpenAI (and OpenAI-compatible) LLM provider adapter using ChatOpenAI."""

    provider_name = "openai"

    def _api_key(self) -> str:
        return settings.resolve_llm_api_key(self.provider_name)

    def is_configured(self) -> bool:
        return bool(self._api_key())

    def credential_fingerprint(self) -> str:
        key = self._api_key()
        if not key:
            return "unconfigured"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    def known_models(self) -> tuple[str, ...]:
        configured = (settings.LLM_MODEL or settings.OPENAI_MODEL or "gpt-4o-mini").strip()
        return tuple(dict.fromkeys((configured, *_OPENAI_MODEL_CATALOG.keys())))

    def validate_model(self, model_id: str) -> tuple[bool, str | None]:
        cleaned = (model_id or "").strip()
        if not cleaned:
            return False, "OpenAI model identifier cannot be empty."
        if ":" in cleaned:
            return False, f"Model '{cleaned}' is not a valid OpenAI model identifier."
        return True, None

    def get_model_spec(self, model_id: str) -> ModelSpec:
        cleaned = (model_id or "").strip() or settings.OPENAI_MODEL or "gpt-4o-mini"
        profile = _OPENAI_MODEL_CATALOG.get(cleaned, {})
        is_reasoning = bool(profile.get("is_reasoning_model", _looks_like_openai_reasoning(cleaned)))
        cfg_in = int(settings.LLM_MAX_INPUT_TOKENS or 0)
        cfg_out = int(settings.LLM_MAX_OUTPUT_TOKENS or 0)

        spec = ModelSpec(
            provider=self.provider_name,
            model_id=cleaned,
            context_window=int(profile.get("context_window", 128000)),
            max_input_tokens=max(400, cfg_in if cfg_in > 0 else int(profile.get("max_input_tokens", 12000))),
            max_output_tokens=max(200, cfg_out if cfg_out > 0 else int(profile.get("max_output_tokens", 4000))),
            tpm_limit=int(profile.get("tpm_limit", 100000)),
            rpm_limit=int(profile.get("rpm_limit", 60)),
            safety_ratio=0.9,
            max_concurrency=max(1, int(settings.LLM_MODEL_MAX_CONCURRENT_REQUESTS)),
            timeout_seconds=max(5.0, float(settings.LLM_REQUEST_TIMEOUT_SECONDS)),
            supports_structured_output=True,
            supports_strict_json_schema=bool(profile.get("supports_strict_json_schema", True)),
            supports_json_mode=True,
            is_reasoning_model=is_reasoning,
            reasoning_reserve_tokens=int(profile.get("reasoning_reserve_tokens", 1500 if is_reasoning else 0)),
            supports_temperature=bool(profile.get("supports_temperature", not is_reasoning)),
            default_temperature=float(profile.get("default_temperature", 0.0)),
            cost_per_1k_input_usd=float(profile.get("cost_per_1k_input_usd", 0.00015)),
            cost_per_1k_output_usd=float(profile.get("cost_per_1k_output_usd", 0.0006)),
        )
        return apply_model_spec_overrides(spec)

    def build_chat_model(
        self,
        model_id: str,
        *,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
        http_client: httpx.Client | None = None,
    ) -> ChatOpenAI:
        api_key = self._api_key()
        if not api_key:
            raise ValueError("LLM_API_KEY / OPENAI_API_KEY is not configured")
        spec = self.get_model_spec(model_id)
        kwargs: dict[str, Any] = {
            "api_key": api_key,
            "model": spec.model_id,
            "max_retries": 0,
            "request_timeout": float(timeout_seconds or spec.timeout_seconds),
            "max_tokens": int(max_output_tokens or spec.effective_max_output_tokens),
        }
        if spec.supports_temperature:
            kwargs["temperature"] = spec.default_temperature
        if (settings.LLM_PROVIDER or "").strip().lower() == "openai" and settings.LLM_BASE_URL.strip():
            kwargs["base_url"] = settings.LLM_BASE_URL.strip()
        if http_client is not None:
            kwargs["http_client"] = http_client
        return ChatOpenAI(**kwargs)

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
        response_headers_out: dict[str, str] | None = None,
    ) -> tuple[T, list[str], dict[str, int] | None]:
        spec = self.get_model_spec(model_id)
        effective_out = (
            max(int(max_output_tokens), spec.effective_max_output_tokens)
            if max_output_tokens is not None
            else spec.effective_max_output_tokens
        )
        timeout = float(timeout_seconds or spec.timeout_seconds)
        http_client = build_header_capturing_httpx_client(
            response_headers_out,
            timeout_seconds=timeout,
        )
        try:
            build_kwargs: dict[str, Any] = {
                "max_output_tokens": effective_out,
                "timeout_seconds": timeout,
            }
            if http_client is not None and supports_param(self.build_chat_model, "http_client"):
                build_kwargs["http_client"] = http_client
            llm = self.build_chat_model(model_id, **build_kwargs)
            return invoke_langchain_structured_once(
                llm,
                prompt,
                prompt_inputs,
                schema,
                operation_name=operation_name,
                provider_name=self.provider_name,
                model_name=spec.model_id,
                diagnostics_out=diagnostics_out,
                use_strict_schema=spec.supports_strict_json_schema,
                supports_json_mode=spec.supports_json_mode,
            )
        finally:
            if http_client is not None:
                http_client.close()
