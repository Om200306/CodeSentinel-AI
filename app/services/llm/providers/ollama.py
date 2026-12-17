from __future__ import annotations

from typing import Any, TypeVar

from langchain_core.prompts import ChatPromptTemplate
from langchain_ollama import ChatOllama
from pydantic import BaseModel

from app.config import settings
from app.services.llm.providers.base import (
    BaseLLMProvider,
    ModelSpec,
    apply_model_spec_overrides,
    invoke_langchain_structured_once,
)

T = TypeVar("T", bound=BaseModel)


class OllamaProvider(BaseLLMProvider):
    """Local Ollama LLM provider adapter using ChatOllama."""

    provider_name = "ollama"

    def _base_url(self) -> str:
        if (settings.LLM_PROVIDER or "").strip().lower() == "ollama" and (settings.LLM_BASE_URL or "").strip():
            return settings.LLM_BASE_URL.strip()
        return (settings.OLLAMA_BASE_URL or "").strip()

    def is_configured(self) -> bool:
        base_url = self._base_url()
        if not base_url:
            return False
        # Ollama is usable either when explicitly primary or when OLLAMA_ENABLED=True.
        return bool(settings.OLLAMA_ENABLED or settings.LLM_PROVIDER.strip().lower() == "ollama")

    def credential_fingerprint(self) -> str:
        return "local-ollama"

    def known_models(self) -> tuple[str, ...]:
        configured = (settings.OLLAMA_MODEL or settings.LLM_MODEL or "qwen3:1.7b").strip()
        return (configured, "qwen3:1.7b", "qwen2.5-coder:7b", "llama3.1:8b")

    def validate_model(self, model_id: str) -> tuple[bool, str | None]:
        cleaned = (model_id or "").strip()
        if not cleaned:
            return False, "Ollama model identifier cannot be empty."
        return True, None

    def get_model_spec(self, model_id: str) -> ModelSpec:
        cleaned = (model_id or "").strip() or (settings.LLM_MODEL if (settings.LLM_PROVIDER or "").strip().lower() == "ollama" and settings.LLM_MODEL.strip() else "") or settings.OLLAMA_MODEL or settings.LLM_MODEL or "qwen3:1.7b"
        cfg_in = int(settings.LLM_MAX_INPUT_TOKENS or 0)
        cfg_out = int(settings.LLM_MAX_OUTPUT_TOKENS or 0)
        spec = ModelSpec(
            provider=self.provider_name,
            model_id=cleaned,
            context_window=32768,
            max_input_tokens=max(400, cfg_in if cfg_in > 0 else 6000),
            max_output_tokens=max(200, cfg_out if cfg_out > 0 else 2500),
            tpm_limit=120000,
            rpm_limit=120,
            safety_ratio=1.0,
            max_concurrency=max(1, min(2, int(settings.LLM_MODEL_MAX_CONCURRENT_REQUESTS))),
            timeout_seconds=max(5.0, float(settings.LLM_REQUEST_TIMEOUT_SECONDS)),
            supports_structured_output=True,
            supports_json_mode=True,
            cost_per_1k_input_usd=0.0,
            cost_per_1k_output_usd=0.0,
        )
        return apply_model_spec_overrides(spec)

    def build_chat_model(
        self,
        model_id: str,
        *,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
    ) -> ChatOllama:
        spec = self.get_model_spec(model_id)
        timeout = float(timeout_seconds or spec.timeout_seconds)
        out_tokens = int(max_output_tokens or spec.max_output_tokens)
        return ChatOllama(
            model=spec.model_id,
            base_url=self._base_url(),
            temperature=0,
            num_predict=out_tokens,
            client_kwargs={"timeout": timeout},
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
        response_headers_out: dict[str, str] | None = None,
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
