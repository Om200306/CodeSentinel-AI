from __future__ import annotations

import copy
import hashlib
from typing import Any, TypeVar

import httpx
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel

from app.config import settings
from app.core.metrics import metrics_registry
from app.core.security import redact_secrets
from app.services.llm.exceptions import LLMResponseError
from app.services.llm.providers.base import (
    BaseLLMProvider,
    ModelSpec,
    _accumulate_usage_into_diag,
    apply_model_spec_overrides,
    inspect_raw_message,
)
from app.services.llm.structured_output import (
    _resolve_schema_refs,
    build_json_mode_messages,
    parse_and_validate_json,
)

T = TypeVar("T", bound=BaseModel)

_GEMINI_MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "gemini-2.5-flash": {
        "context_window": 1048576,
        "tpm_limit": 250000,
        "rpm_limit": 10,
        "rpd_limit": 250,
        "cost_per_1k_input_usd": 0.00015,
        "cost_per_1k_output_usd": 0.0006,
    },
    "gemini-2.5-flash-lite": {
        "context_window": 1048576,
        "tpm_limit": 250000,
        "rpm_limit": 15,
        "rpd_limit": 1000,
        "cost_per_1k_input_usd": 0.0001,
        "cost_per_1k_output_usd": 0.0004,
    },
    "gemini-2.0-flash": {
        "context_window": 1048576,
        "tpm_limit": 1000000,
        "rpm_limit": 15,
        "rpd_limit": 1500,
        "cost_per_1k_input_usd": 0.0001,
        "cost_per_1k_output_usd": 0.0004,
    },
}


class GeminiHTTPStatusError(RuntimeError):
    """HTTP error returned by the Google Gemini API preserving status and headers."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        response: httpx.Response | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response


def _clean_gemini_schema(node: Any) -> Any:
    """Convert Pydantic JSON schema into Gemini responseSchema-compatible subset."""
    if isinstance(node, list):
        return [_clean_gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {}
    if "anyOf" in node and isinstance(node["anyOf"], list):
        variants = [_clean_gemini_schema(v) for v in node["anyOf"]]
        non_null = [v for v in variants if v != {"type": "null"}]
        has_null = any(v == {"type": "null"} for v in variants)
        if len(non_null) == 1 and isinstance(non_null[0], dict):
            merged = dict(non_null[0])
            if has_null:
                merged["nullable"] = True
            if node.get("description"):
                merged["description"] = node["description"]
            return merged

    skip_keys = {
        "additionalProperties",
        "title",
        "default",
        "$schema",
        "exclusiveMinimum",
        "exclusiveMaximum",
    }
    for k, v in node.items():
        if k in skip_keys:
            continue
        if k == "properties" and isinstance(v, dict):
            out["properties"] = {
                prop_k: _clean_gemini_schema(prop_v) for prop_k, prop_v in v.items()
            }
            continue
        out[k] = _clean_gemini_schema(v)
    return out


def build_gemini_response_schema(schema: type[BaseModel]) -> dict[str, Any]:
    raw = copy.deepcopy(schema.model_json_schema())
    defs = raw.get("$defs", {})
    resolved = _resolve_schema_refs(raw, defs if isinstance(defs, dict) else {})
    cleaned = _clean_gemini_schema(resolved)
    return cleaned if isinstance(cleaned, dict) else {}


class GeminiProvider(BaseLLMProvider):
    """Google Gemini LLM provider adapter using REST API over httpx (or langchain-google-genai if available)."""

    provider_name = "gemini"

    def __init__(self, *, http_transport: httpx.BaseTransport | None = None) -> None:
        self._http_transport = http_transport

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
        return tuple(_GEMINI_MODEL_CATALOG.keys())

    def fallback_models(self, current_model: str | None = None) -> tuple[str, ...]:
        return ("gemini-2.5-flash", "gemini-2.5-flash-lite")

    def validate_model(self, model_id: str) -> tuple[bool, str | None]:
        cleaned = (model_id or "").strip()
        if not cleaned:
            return False, "Gemini model identifier cannot be empty."
        if "/" in cleaned or ":" in cleaned:
            return False, f"Model '{cleaned}' is not a valid Gemini model identifier."
        return True, None

    def get_model_spec(self, model_id: str) -> ModelSpec:
        cleaned = (model_id or "").strip() or settings.GEMINI_MODEL or "gemini-2.5-flash"
        profile = _GEMINI_MODEL_CATALOG.get(cleaned, {})
        cfg_in = int(settings.LLM_MAX_INPUT_TOKENS or 0)
        cfg_out = int(settings.LLM_MAX_OUTPUT_TOKENS or 0)
        is_reasoning = "2.5" in cleaned.lower()
        spec = ModelSpec(
            provider=self.provider_name,
            model_id=cleaned,
            context_window=int(profile.get("context_window", 1048576)),
            max_input_tokens=max(400, cfg_in if cfg_in > 0 else int(profile.get("max_input_tokens", 12000))),
            max_output_tokens=max(200, cfg_out if cfg_out > 0 else int(profile.get("max_output_tokens", 4000))),
            is_reasoning_model=is_reasoning,
            reasoning_reserve_tokens=1000 if is_reasoning else 0,
            tpm_limit=int(profile.get("tpm_limit", settings.GEMINI_TPM_LIMIT)),
            rpm_limit=int(profile.get("rpm_limit", settings.GEMINI_RPM_LIMIT)),
            rpd_limit=profile.get("rpd_limit"),
            safety_ratio=0.9,
            max_concurrency=max(1, int(settings.LLM_MODEL_MAX_CONCURRENT_REQUESTS)),
            timeout_seconds=max(5.0, float(settings.LLM_REQUEST_TIMEOUT_SECONDS)),
            supports_structured_output=True,
            supports_json_mode=True,
            # Google AI Studio free tier shares project-level quota per model family.
            quota_group=f"gemini:{cleaned}",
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
    ) -> Any:
        if not self.is_configured():
            raise ValueError("LLM_API_KEY / GEMINI_API_KEY is not configured")
        spec = self.get_model_spec(model_id)
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI  # type: ignore[import-not-found]

            return ChatGoogleGenerativeAI(
                model=spec.model_id,
                google_api_key=self._api_key(),
                temperature=0.2,
                max_output_tokens=int(max_output_tokens or spec.max_output_tokens),
                timeout=float(timeout_seconds or spec.timeout_seconds),
                max_retries=0,
            )
        except ImportError:
            return {
                "provider": self.provider_name,
                "model": spec.model_id,
                "base_url": settings.GEMINI_BASE_URL,
            }

    def _build_payload(
        self,
        messages: list[BaseMessage],
        schema: type[BaseModel],
        *,
        max_output_tokens: int,
        include_response_schema: bool = True,
    ) -> dict[str, Any]:
        system_parts: list[str] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            text = str(msg.content or "")
            if msg.type == "system":
                system_parts.append(text)
            elif msg.type == "ai":
                contents.append({"role": "model", "parts": [{"text": text}]})
            else:
                contents.append({"role": "user", "parts": [{"text": text}]})

        gen_config: dict[str, Any] = {
            "temperature": 0.2,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
        }
        if include_response_schema:
            gen_config["responseSchema"] = build_gemini_response_schema(schema)

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_config,
        }
        if system_parts:
            payload["systemInstruction"] = {
                "parts": [{"text": "\n\n".join(system_parts)}]
            }
        return payload

    def _post_and_parse(
        self,
        *,
        url: str,
        payload: dict[str, Any],
        timeout: float,
        schema: type[T],
        operation_name: str,
        spec: ModelSpec,
        diagnostics_out: dict[str, int] | None,
        response_headers_out: dict[str, str] | None,
    ) -> tuple[T, list[str], dict[str, int] | None]:
        client_kwargs: dict[str, Any] = {"timeout": timeout}
        if self._http_transport is not None:
            client_kwargs["transport"] = self._http_transport

        with httpx.Client(**client_kwargs) as client:
            resp = client.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self._api_key(),
                },
                json=payload,
            )

        if response_headers_out is not None and getattr(resp, "headers", None):
            for hk, hv in resp.headers.items():
                response_headers_out[str(hk).lower()] = str(hv)

        if resp.status_code >= 400:
            err_detail = resp.text[:400]
            try:
                err_json = resp.json()
                err_detail = str(err_json.get("error", {}).get("message") or err_detail)
            except (ValueError, KeyError, TypeError):
                err_detail = resp.text[:400]
            raise GeminiHTTPStatusError(
                f"Gemini API error HTTP {resp.status_code}: {redact_secrets(err_detail)}",
                status_code=resp.status_code,
                response=resp,
            )

        data = resp.json()
        candidates = data.get("candidates") or []
        content_text = ""
        finish_reason = None
        if candidates and isinstance(candidates[0], dict):
            first = candidates[0]
            finish_reason = first.get("finishReason")
            parts = ((first.get("content") or {}).get("parts")) or []
            content_text = "".join(
                str(part.get("text") or "") for part in parts if isinstance(part, dict)
            )

        usage_meta = data.get("usageMetadata") or {}
        input_tok = int(usage_meta.get("promptTokenCount") or 0)
        output_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        total_tok = int(usage_meta.get("totalTokenCount") or (input_tok + output_tok))

        norm_finish = (
            "length"
            if str(finish_reason or "").upper() == "MAX_TOKENS"
            else "content_filter"
            if str(finish_reason or "").upper() == "SAFETY"
            else str(finish_reason or "stop").lower()
        )
        ai_msg = AIMessage(
            content=content_text,
            response_metadata={"finish_reason": norm_finish},
            usage_metadata={
                "input_tokens": input_tok,
                "output_tokens": output_tok,
                "total_tokens": total_tok,
            },
        )
        usage = inspect_raw_message(ai_msg, operation_name)
        combined_usage = _accumulate_usage_into_diag(diagnostics_out, usage)
        try:
            validated, warnings = parse_and_validate_json(ai_msg, schema)
        except LLMResponseError as exc:
            exc.usage = combined_usage
            if diagnostics_out is not None:
                diagnostics_out["structured_output_failures"] = (
                    diagnostics_out.get("structured_output_failures", 0) + 1
                )
            metrics_registry.record_llm_structured_output_failure(
                provider=self.provider_name,
                model=spec.model_id,
                error_type=exc.error_category,
            )
            raise
        if warnings and diagnostics_out is not None:
            diagnostics_out["repair_attempts"] = diagnostics_out.get("repair_attempts", 0) + 1
            metrics_registry.record_llm_json_repair(
                provider=self.provider_name,
                model=spec.model_id,
                outcome="succeeded",
            )
        return validated, warnings, combined_usage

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
        if not self.is_configured():
            raise ValueError("LLM_API_KEY / GEMINI_API_KEY is not configured")

        spec = self.get_model_spec(model_id)
        timeout = float(timeout_seconds or spec.timeout_seconds)
        out_tokens = int(max_output_tokens or spec.effective_max_output_tokens)
        messages = prompt.format_messages(**prompt_inputs)
        payload = self._build_payload(messages, schema, max_output_tokens=out_tokens)

        base_url = (settings.GEMINI_BASE_URL or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        url = f"{base_url}/models/{spec.model_id}:generateContent"

        try:
            return self._post_and_parse(
                url=url,
                payload=payload,
                timeout=timeout,
                schema=schema,
                operation_name=operation_name,
                spec=spec,
                diagnostics_out=diagnostics_out,
                response_headers_out=response_headers_out,
            )
        except (LLMResponseError, GeminiHTTPStatusError) as exc:
            should_json_fallback = (
                isinstance(exc, LLMResponseError)
                or (isinstance(exc, GeminiHTTPStatusError) and exc.status_code == 400)
            )
            if not should_json_fallback:
                raise
            if diagnostics_out is not None:
                diagnostics_out["json_mode_fallback_attempts"] = (
                    diagnostics_out.get("json_mode_fallback_attempts", 0) + 1
                )
            json_messages = build_json_mode_messages(prompt, prompt_inputs, schema)
            fallback_payload = self._build_payload(
                json_messages,
                schema,
                max_output_tokens=out_tokens,
                include_response_schema=False,
            )
            return self._post_and_parse(
                url=url,
                payload=fallback_payload,
                timeout=timeout,
                schema=schema,
                operation_name=f"{operation_name} (json fallback)",
                spec=spec,
                diagnostics_out=diagnostics_out,
                response_headers_out=response_headers_out,
            )
