from __future__ import annotations

import hashlib
from typing import Any, TypeVar

from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from app.config import settings
from app.services.llm.providers.base import (
    BaseLLMProvider,
    ModelSpec,
    apply_model_spec_overrides,
    invoke_langchain_structured_once,
)

T = TypeVar("T", bound=BaseModel)


class OpenAIProvider(BaseLLMProvider):
    """Optional OpenAI LLM provider adapter using ChatOpenAI."""

    provider_name = "openai"

    def is_configured(self) -> bool:
        return bool((settings.OPENAI_API_KEY or "").strip())

    def credential_fingerprint(self) -> str:
        key = (settings.OPENAI_API_KEY or "").strip()
        if not key:
            return "unconfigured"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    def known_models(self) -> tuple[str, ...]:
        configured = (settings.OPENAI_MODEL or "gpt-4o-mini").strip()
        return (configured, "gpt-4o-mini", "gpt-4o")

    def validate_model(self, model_id: str) -> tuple[bool, str | None]:
        cleaned = (model_id or "").strip()
        if not cleaned:
            return False, "OpenAI model identifier cannot be empty."
        if ":" in cleaned:
            return False, f"Model '{cleaned}' is not a valid OpenAI model identifier."
        return True, None

    def get_model_spec(self, model_id: str) -> ModelSpec:
        cleaned = (model_id or "").strip() or settings.OPENAI_MODEL or "gpt-4o-mini"
        spec = ModelSpec(
            provider=self.provider_name,
            model_id=cleaned,
            context_window=128000,
            max_input_tokens=max(400, int(settings.LLM_MAX_INPUT_TOKENS)),
            max_output_tokens=max(200, int(settings.LLM_MAX_OUTPUT_TOKENS)),
            tpm_limit=100000,
            rpm_limit=60,
            safety_ratio=0.9,
            max_concurrency=max(1, int(settings.LLM_MODEL_MAX_CONCURRENT_REQUESTS)),
            timeout_seconds=max(5.0, float(settings.LLM_REQUEST_TIMEOUT_SECONDS)),
            supports_structured_output=True,
            supports_json_mode=True,
            cost_per_1k_input_usd=0.00015,
            cost_per_1k_output_usd=0.0006,
        )
        return apply_model_spec_overrides(spec)

    def build_chat_model(
        self,
        model_id: str,
        *,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> ChatOpenAI:
        if not self.is_configured():
            raise ValueError("OPENAI_API_KEY is not configured")
        spec = self.get_model_spec(model_id)
        return ChatOpenAI(
            api_key=settings.OPENAI_API_KEY,
            model=spec.model_id,
            temperature=0,
            max_retries=0,
            request_timeout=float(timeout_seconds or spec.timeout_seconds),
            max_tokens=int(max_output_tokens or spec.max_output_tokens),
        )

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
        llm = self.build_chat_model(
            model_id,
            max_output_tokens=max_output_tokens,
            timeout_seconds=timeout_seconds,
        )
        return invoke_langchain_structured_once(
            llm,
            prompt,
            prompt_inputs,
            schema,
            operation_name=operation_name,
            provider_name=self.provider_name,
            model_name=model_id,
            diagnostics_out=diagnostics_out,
            use_strict_schema=False,
            supports_json_mode=True,
        )
