from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any, TypeVar

import httpx
from langchain_core.prompts import ChatPromptTemplate
from langchain_groq import ChatGroq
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

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Verified Groq model profiles (overridable via settings / LLM_MODEL_LIMITS_JSON).
_GROQ_MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "openai/gpt-oss-20b": {
        "context_window": 131072,
        "max_input_tokens": 2400,
        "max_output_tokens": 2000,
        "tpm_limit": 8000,
        "rpm_limit": 30,
        "tpd_limit": 200000,
        "rpd_limit": 1000,
        "supports_strict_json_schema": True,
        "is_reasoning_model": True,
        "reasoning_reserve_tokens": 1000,
        "cost_per_1k_input_usd": 0.0001,
        "cost_per_1k_output_usd": 0.0003,
    },
    "openai/gpt-oss-120b": {
        "context_window": 131072,
        "max_input_tokens": 2400,
        "max_output_tokens": 2000,
        "tpm_limit": 8000,
        "rpm_limit": 30,
        "tpd_limit": 200000,
        "rpd_limit": 1000,
        "supports_strict_json_schema": True,
        "is_reasoning_model": True,
        "reasoning_reserve_tokens": 1000,
        "cost_per_1k_input_usd": 0.00015,
        "cost_per_1k_output_usd": 0.00075,
    },
    "llama-3.3-70b-versatile": {
        "context_window": 131072,
        "max_input_tokens": 3600,
        "max_output_tokens": 2000,
        "tpm_limit": 12000,
        "rpm_limit": 30,
        "tpd_limit": 100000,
        "rpd_limit": 1000,
        "supports_strict_json_schema": False,
        "is_reasoning_model": False,
        "cost_per_1k_input_usd": 0.00059,
        "cost_per_1k_output_usd": 0.00079,
    },
    "llama-3.1-8b-instant": {
        "context_window": 131072,
        "max_input_tokens": 1800,
        "max_output_tokens": 1500,
        "tpm_limit": 6000,
        "rpm_limit": 30,
        "tpd_limit": 500000,
        "rpd_limit": 14400,
        "supports_strict_json_schema": False,
        "is_reasoning_model": False,
        "cost_per_1k_input_usd": 0.00005,
        "cost_per_1k_output_usd": 0.00008,
    },
}


class GroqProvider(BaseLLMProvider):
    """Groq Cloud LLM provider adapter with /models validation and strict/json_mode structured output."""

    provider_name = "groq"

    def __init__(self, *, http_transport: httpx.BaseTransport | None = None) -> None:
        self._http_transport = http_transport
        self._lock = threading.Lock()
        self._unavailable_models: dict[str, str] = {}
        self._remote_models_cache: set[str] | None = None
        self._remote_models_fetched_at: float = 0.0
        self._remote_models_cred_fp: str = ""
        self._models_fetch_lock = threading.Lock()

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
        return tuple(_GROQ_MODEL_CATALOG.keys())

    def fallback_models(self, current_model: str | None = None) -> tuple[str, ...]:
        return (
            "openai/gpt-oss-20b",
            "openai/gpt-oss-120b",
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
        )

    def mark_model_unavailable(self, model_id: str, *, reason: str = "model_not_found") -> None:
        """Record a model as unavailable after HTTP 404 / deprecation so it is not called again."""
        cleaned = (model_id or "").strip().lower()
        if not cleaned:
            return
        with self._lock:
            self._unavailable_models[cleaned] = reason
            if self._remote_models_cache is not None:
                self._remote_models_cache.discard(cleaned)
        logger.warning("Marked Groq model '%s' unavailable: %s", model_id, reason)

    def clear_model_cache(self) -> None:
        with self._lock:
            self._unavailable_models.clear()
            self._remote_models_cache = None
            self._remote_models_fetched_at = 0.0
            self._remote_models_cred_fp = ""

    def refresh_available_models(self, *, force: bool = False) -> set[str] | None:
        """Fetch active model IDs from Groq /openai/v1/models with TTL caching."""
        if not settings.GROQ_VALIDATE_MODELS or not self.is_configured():
            return None
        key = self._api_key()
        if self._http_transport is None and (
            key.startswith(("test", "fake", "your_")) or len(key) < 20
        ):
            return None

        ttl = max(10, int(getattr(settings, "GROQ_MODEL_CACHE_TTL_SECONDS", settings.GROQ_MODEL_VALIDATION_TTL_SECONDS)))
        cred_fp = self.credential_fingerprint()
        now = time.monotonic()
        with self._lock:
            if (
                not force
                and self._remote_models_cache is not None
                and self._remote_models_cred_fp == cred_fp
                and (now - self._remote_models_fetched_at) < ttl
            ):
                return set(self._remote_models_cache)

        with self._models_fetch_lock:
            now = time.monotonic()
            with self._lock:
                if (
                    not force
                    and self._remote_models_cache is not None
                    and self._remote_models_cred_fp == cred_fp
                    and (now - self._remote_models_fetched_at) < ttl
                ):
                    return set(self._remote_models_cache)

            client_kwargs: dict[str, Any] = {"timeout": 5.0}
            if self._http_transport is not None:
                client_kwargs["transport"] = self._http_transport

            try:
                with httpx.Client(**client_kwargs) as client:
                    resp = client.get(
                        "https://api.groq.com/openai/v1/models",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                if resp.status_code != 200:
                    logger.debug("Groq /models check returned HTTP %s; skipping remote filter", resp.status_code)
                    return None
                items = resp.json().get("data") or []
                active_ids = {
                    str(item.get("id") or "").strip().lower()
                    for item in items
                    if isinstance(item, dict) and item.get("id") and item.get("active", True) is not False
                }
                with self._lock:
                    self._remote_models_cache = active_ids
                    self._remote_models_fetched_at = time.monotonic()
                    self._remote_models_cred_fp = cred_fp
                return set(active_ids)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Groq /models validation skipped (%s)", type(exc).__name__)
                return None

    def validate_model(self, model_id: str) -> tuple[bool, str | None]:
        cleaned = (model_id or "").strip()
        if not cleaned:
            return False, "Groq model identifier cannot be empty."
        if ":" in cleaned:
            return False, f"Model '{cleaned}' appears to be an Ollama tag, not a Groq model ID."

        lowered = cleaned.lower()
        if lowered in settings.groq_disabled_models_set:
            return False, f"Model '{cleaned}' is disabled by GROQ_DISABLED_MODELS."

        with self._lock:
            if lowered in self._unavailable_models:
                return False, f"Model '{cleaned}' previously returned unavailable ({self._unavailable_models[lowered]})."

        active_remote = self.refresh_available_models()
        if active_remote is not None and lowered not in active_remote:
            return False, f"Model '{cleaned}' is not available in Groq /models catalog."

        return True, None

    def get_model_spec(self, model_id: str) -> ModelSpec:
        cleaned = (model_id or "").strip() or settings.effective_groq_model
        profile = _GROQ_MODEL_CATALOG.get(cleaned, {})
        configured_tpm = int(
            profile.get("tpm_limit")
            or settings.GROQ_TPM_LIMIT
            or settings.LLM_TPM_LIMIT
        )
        if cleaned.startswith("openai/gpt-oss") and settings.GROQ_TPM_LIMIT:
            configured_tpm = min(configured_tpm, int(settings.GROQ_TPM_LIMIT))

        is_reasoning = bool(profile.get("is_reasoning_model", "gpt-oss" in cleaned.lower()))
        default_in = int(profile.get("max_input_tokens", min(4000, max(1200, int(configured_tpm * 0.35)))))
        default_out = int(profile.get("max_output_tokens", 2000))
        cfg_in = int(settings.LLM_MAX_INPUT_TOKENS or 0)
        cfg_out = int(settings.LLM_MAX_OUTPUT_TOKENS or 0)

        supports_strict = bool(
            profile.get(
                "supports_strict_json_schema",
                "gpt-oss" in cleaned.lower(),
            )
        )

        spec = ModelSpec(
            provider=self.provider_name,
            model_id=cleaned,
            context_window=int(profile.get("context_window", 131072)),
            max_input_tokens=max(400, cfg_in if cfg_in > 0 else default_in),
            max_output_tokens=max(200, cfg_out if cfg_out > 0 else default_out),
            tpm_limit=max(1000, configured_tpm),
            rpm_limit=max(1, int(profile.get("rpm_limit", settings.GROQ_RPM_LIMIT))),
            tpd_limit=profile.get("tpd_limit"),
            rpd_limit=profile.get("rpd_limit"),
            safety_ratio=float(settings.GROQ_TPM_SAFETY_RATIO),
            max_concurrency=max(1, int(settings.LLM_MODEL_MAX_CONCURRENT_REQUESTS)),
            timeout_seconds=max(5.0, float(settings.LLM_REQUEST_TIMEOUT_SECONDS)),
            supports_structured_output=True,
            supports_strict_json_schema=supports_strict,
            supports_json_mode=True,
            is_reasoning_model=is_reasoning,
            reasoning_reserve_tokens=int(profile.get("reasoning_reserve_tokens", 1000 if is_reasoning else 0)),
            supports_temperature=bool(profile.get("supports_temperature", True)),
            default_temperature=float(profile.get("default_temperature", 0.2)),
            cost_per_1k_input_usd=float(profile.get("cost_per_1k_input_usd", 0.0)),
            cost_per_1k_output_usd=float(profile.get("cost_per_1k_output_usd", 0.0)),
        )
        return apply_model_spec_overrides(spec)

    def build_chat_model(
        self,
        model_id: str,
        *,
        max_output_tokens: int | None = None,
        timeout_seconds: float | None = None,
        http_client: httpx.Client | None = None,
    ) -> ChatGroq:
        api_key = self._api_key()
        if not api_key:
            raise ValueError("LLM_API_KEY / GROQ_API_KEY is not configured")

        spec = self.get_model_spec(model_id)
        timeout = float(timeout_seconds or spec.timeout_seconds)
        out_tokens = int(max_output_tokens or spec.effective_max_output_tokens)

        groq_kwargs: dict[str, Any] = {
            "groq_api_key": api_key,
            "model": spec.model_id,
            # Disable Groq SDK internal retries so centralized RetryHandler is the sole retry layer.
            "max_retries": 0,
            "request_timeout": timeout,
            "max_tokens": out_tokens,
        }
        if spec.supports_temperature:
            groq_kwargs["temperature"] = spec.default_temperature
        if http_client is not None:
            groq_kwargs["http_client"] = http_client
        if spec.is_reasoning_model:
            groq_kwargs["model_kwargs"] = {
                "include_reasoning": bool(settings.GROQ_INCLUDE_REASONING),
            }
            if settings.GROQ_REASONING_EFFORT:
                groq_kwargs["reasoning_effort"] = settings.GROQ_REASONING_EFFORT
        return ChatGroq(**groq_kwargs)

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
                use_strict_schema=spec.supports_strict_json_schema,
                supports_json_mode=spec.supports_json_mode,
                provider_name=self.provider_name,
                model_name=spec.model_id,
                diagnostics_out=diagnostics_out,
            )
        finally:
            if http_client is not None:
                http_client.close()
