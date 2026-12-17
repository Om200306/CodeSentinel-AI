from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any

try:
    from celery.exceptions import SoftTimeLimitExceeded, TimeLimitExceeded
except ImportError:  # pragma: no cover
    class SoftTimeLimitExceeded(Exception):
        pass

    class TimeLimitExceeded(Exception):
        pass


def is_fatal_cancellation_error(exc: BaseException) -> bool:
    """Return True for Celery task time limits and process/async cancellation errors."""
    return isinstance(
        exc,
        (
            SoftTimeLimitExceeded,
            TimeLimitExceeded,
            KeyboardInterrupt,
            SystemExit,
            asyncio.CancelledError,
        ),
    )


class LLMErrorCategory(StrEnum):
    """Normalized classification for LLM provider and response errors."""

    BAD_REQUEST = "bad_request"
    AUTH_ERROR = "auth_error"
    PERMISSION_DENIED = "permission_denied"
    NOT_FOUND = "not_found"
    RATE_LIMIT = "rate_limit"
    DAILY_QUOTA_EXHAUSTED = "daily_quota_exhausted"
    SERVER_ERROR = "server_error"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    SCHEMA_ERROR = "schema_error"
    RESPONSE_ERROR = "response_error"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    PRIVACY_POLICY_BLOCKED = "privacy_policy_blocked"
    ALL_PROVIDERS_EXHAUSTED = "all_providers_exhausted"


class LLMResponseError(ValueError):
    """Base error for missing, malformed, refused, or invalid LLM responses."""

    error_category: str = "response_error"

    def __init__(
        self,
        message: str = "",
        *,
        usage: dict[str, int] | None = None,
    ) -> None:
        super().__init__(message)
        self.usage = usage


class LLMEmptyResponseError(LLMResponseError):
    """Raised when the LLM returns HTTP 200 OK with empty/whitespace content."""

    error_category = "empty_response"


class LLMTruncatedResponseError(LLMResponseError):
    """Raised when the LLM response was truncated (finish_reason=length)."""

    error_category = "truncated_response"


class LLMRefusalError(LLMResponseError):
    """Raised when the LLM refuses to answer or triggers content filtering."""

    error_category = "refusal"


class LLMInvalidJSONError(LLMResponseError):
    """Raised when the LLM returns non-empty output that is not valid JSON."""

    error_category = "invalid_json"


class LLMParsingError(LLMResponseError):
    """Raised when parsed JSON fails Pydantic schema validation."""

    error_category = "parsing_error"


class LLMManagerError(RuntimeError):
    """Base exception raised by the centralized LLM manager."""

    def __init__(
        self,
        message: str,
        *,
        category: LLMErrorCategory = LLMErrorCategory.UNAVAILABLE,
        provider: str | None = None,
        model: str | None = None,
        status_code: int | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.provider = provider
        self.model = model
        self.status_code = status_code
        self.attempts = attempts or []


class LLMQuotaWaitTimeoutError(LLMManagerError):
    """Raised when waiting for distributed LLM rate-limit capacity exceeds max wait."""


class LLMConcurrencyTimeoutError(LLMQuotaWaitTimeoutError):
    """Raised when waiting for an internal concurrency permit exceeds max wait."""


class LLMAllProvidersExhaustedError(LLMManagerError):
    """Raised when all eligible primary and fallback providers/models fail."""


class LLMPrivacyPolicyError(LLMManagerError):
    """Raised when a private repository blocks fallback to an unauthorized provider."""


@dataclass(slots=True)
class ClassifiedLLMError:
    """Detailed classification of an exception raised during an LLM call."""

    category: LLMErrorCategory
    message: str
    status_code: int | None = None
    retryable: bool = False
    fallback_eligible: bool = True
    disable_credentials: bool = False
    trip_circuit: bool = False
    retry_after_seconds: float | None = None
    provider: str | None = None
    model: str | None = None
    original_error: Exception | None = None


_RETRY_AFTER_TEXT_RE = re.compile(
    r"try again in\s+(?:(\d+(?:\.\d+)?)h)?\s*(?:(\d+(?:\.\d+)?)m)?\s*(\d+(?:\.\d+)?)s",
    re.IGNORECASE,
)
_DURATION_TOKEN_RE = re.compile(
    r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(\d+(?:\.\d+)?)(ms|s)",
    re.IGNORECASE,
)


def extract_status_code(exc: Exception) -> int | None:
    """Extract an HTTP status code from provider SDK or httpx exceptions."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    resp_status = getattr(response, "status_code", None) if response is not None else None
    if isinstance(resp_status, int):
        return resp_status
    return None


def parse_retry_after_value(raw_value: Any) -> float | None:
    """Parse Retry-After or provider reset header into seconds."""
    if raw_value is None:
        return None
    raw = str(raw_value).strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass

    dur_match = _DURATION_TOKEN_RE.fullmatch(raw)
    if dur_match:
        hours = float(dur_match.group(1) or 0.0)
        minutes = float(dur_match.group(2) or 0.0)
        val = float(dur_match.group(3) or 0.0)
        unit = dur_match.group(4).lower()
        seconds = val / 1000.0 if unit == "ms" else val
        return max(0.0, hours * 3600.0 + minutes * 60.0 + seconds)

    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (dt - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError):
        return None


def extract_retry_after_seconds(exc: Exception) -> float | None:
    """Extract Retry-After or rate-limit reset delay from exception headers or message."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) if response is not None else None
    if headers and hasattr(headers, "get"):
        for header_name in (
            "retry-after",
            "Retry-After",
            "x-ratelimit-reset-tokens",
            "x-ratelimit-reset-requests",
        ):
            parsed = parse_retry_after_value(headers.get(header_name))
            if parsed is not None:
                return parsed

    match = _RETRY_AFTER_TEXT_RE.search(str(exc))
    if match:
        hours = float(match.group(1) or 0.0)
        minutes = float(match.group(2) or 0.0)
        seconds = float(match.group(3) or 0.0)
        total = hours * 3600.0 + minutes * 60.0 + seconds
        if total > 0:
            return total
    return None


def is_json_validate_failed_error(exc: Exception) -> bool:
    """Return True when a provider rejected generated JSON output (e.g. Groq json_validate_failed)."""
    message = str(exc).lower()
    if any(m in message for m in ("json_validate_failed", "failed_generation", "failed to validate json")):
        return True
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err_obj = body.get("error")
        if isinstance(err_obj, dict) and str(err_obj.get("code") or "").lower() == "json_validate_failed":
            return True
    return False


def is_invalid_schema_rejection(exc: Exception) -> bool:
    """Return True when the provider rejected the JSON Schema definition itself."""
    if is_json_validate_failed_error(exc):
        return False
    message = str(exc).lower()
    markers = (
        "invalid schema",
        "invalid json schema",
        "response_format.json_schema",
        "additionalproperties",
        "schema must",
    )
    return any(marker in message for marker in markers)


def classify_llm_error(
    exc: Exception,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> ClassifiedLLMError:
    """Classify an LLM exception into retry, fallback, credential, and circuit actions."""
    if is_fatal_cancellation_error(exc):
        raise exc

    if isinstance(exc, LLMQuotaWaitTimeoutError):
        return ClassifiedLLMError(
            category=LLMErrorCategory.RATE_LIMIT,
            message=str(exc),
            retryable=False,
            fallback_eligible=True,
            trip_circuit=False,
            provider=provider,
            model=model,
            original_error=exc,
        )

    if isinstance(exc, LLMResponseError):
        return ClassifiedLLMError(
            category=LLMErrorCategory.RESPONSE_ERROR,
            message=str(exc),
            retryable=False,
            fallback_eligible=True,
            trip_circuit=False,
            provider=provider,
            model=model,
            original_error=exc,
        )

    exc_name = type(exc).__name__.lower()
    status_code = extract_status_code(exc)
    message = str(exc)
    lowered = message.lower()
    retry_after = extract_retry_after_seconds(exc)

    if is_json_validate_failed_error(exc):
        return ClassifiedLLMError(
            category=LLMErrorCategory.RESPONSE_ERROR,
            message=message,
            status_code=status_code or 400,
            retryable=False,
            fallback_eligible=True,
            trip_circuit=False,
            provider=provider,
            model=model,
            original_error=exc,
        )

    if is_invalid_schema_rejection(exc):
        return ClassifiedLLMError(
            category=LLMErrorCategory.SCHEMA_ERROR,
            message=message,
            status_code=status_code or 400,
            retryable=False,
            fallback_eligible=True,
            trip_circuit=False,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # 401: Invalid or expired credentials -> disable credentials temporarily and fallback
    if status_code == 401 or exc_name == "authenticationerror" or any(
        m in lowered
        for m in ("invalid api key", "invalid_api_key", "unauthorized", "authentication failed")
    ):
        return ClassifiedLLMError(
            category=LLMErrorCategory.AUTH_ERROR,
            message=message,
            status_code=status_code or 401,
            retryable=False,
            fallback_eligible=True,
            disable_credentials=True,
            trip_circuit=True,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # 403: Permission denied / organization / project access restriction
    if status_code == 403 or exc_name == "permissiondeniederror":
        return ClassifiedLLMError(
            category=LLMErrorCategory.PERMISSION_DENIED,
            message=message,
            status_code=403,
            retryable=False,
            fallback_eligible=True,
            disable_credentials=True,
            trip_circuit=True,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # 404: Model unavailable or decommissioned
    if status_code == 404 or exc_name == "notfounderror" or any(
        m in lowered
        for m in ("model_not_found", "does not exist", "model not found", "not_found")
    ):
        return ClassifiedLLMError(
            category=LLMErrorCategory.NOT_FOUND,
            message=message,
            status_code=status_code or 404,
            retryable=False,
            fallback_eligible=True,
            trip_circuit=True,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # 429 / Quota checks (check daily exhaustion before short-window rate limit)
    is_daily_exhausted = any(
        m in lowered
        for m in (
            "tokens per day",
            "requests per day",
            "daily limit",
            "daily quota",
            "tpd",
            "rpd",
            "exceeded your current quota",
            "insufficient_quota",
        )
    )
    if is_daily_exhausted:
        return ClassifiedLLMError(
            category=LLMErrorCategory.DAILY_QUOTA_EXHAUSTED,
            message=message,
            status_code=status_code or 429,
            retryable=False,
            fallback_eligible=True,
            trip_circuit=True,
            retry_after_seconds=retry_after,
            provider=provider,
            model=model,
            original_error=exc,
        )

    if status_code == 429 or exc_name == "ratelimiterror" or any(
        m in lowered
        for m in (
            "rate limit",
            "rate_limit_exceeded",
            "too many requests",
            "tokens per minute",
            "requests per minute",
            "resource_exhausted",
            "429",
        )
    ):
        return ClassifiedLLMError(
            category=LLMErrorCategory.RATE_LIMIT,
            message=message,
            status_code=status_code or 429,
            retryable=True,
            fallback_eligible=True,
            trip_circuit=False,
            retry_after_seconds=retry_after,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # 400 / 422 Request validation errors (non-retryable, unless provider-specific capability issue)
    if (
        status_code in {400, 422}
        or exc_name in {"badrequesterror", "unprocessableentityerror"}
        or isinstance(exc, ValueError)
    ):
        capability_markers = (
            "does not support",
            "not supported",
            "unsupported",
            "response_format",
            "json_schema",
        )
        is_capability = any(m in lowered for m in capability_markers)
        return ClassifiedLLMError(
            category=(
                LLMErrorCategory.UNSUPPORTED_CAPABILITY
                if is_capability
                else LLMErrorCategory.BAD_REQUEST
            ),
            message=message,
            status_code=status_code or 400,
            retryable=False,
            fallback_eligible=is_capability,
            trip_circuit=False,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # Timeout errors
    if exc_name in {"apitimeouterror", "timeouterror", "readtimeout", "connecttimeout"} or any(
        m in lowered for m in ("timeout", "timed out")
    ):
        return ClassifiedLLMError(
            category=LLMErrorCategory.TIMEOUT,
            message=message,
            status_code=status_code,
            retryable=True,
            fallback_eligible=True,
            trip_circuit=True,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # 502 / 503 / 504 / connection unavailability
    if status_code in {502, 503, 504} or exc_name in {
        "apiconnectionerror",
        "connectionerror",
        "connecterror",
    } or any(
        m in lowered
        for m in (
            "temporarily unavailable",
            "service unavailable",
            "bad gateway",
            "gateway timeout",
            "connection reset",
            "connection refused",
            "connection aborted",
            "502",
            "503",
            "504",
        )
    ):
        return ClassifiedLLMError(
            category=LLMErrorCategory.UNAVAILABLE,
            message=message,
            status_code=status_code,
            retryable=True,
            fallback_eligible=True,
            trip_circuit=True,
            provider=provider,
            model=model,
            original_error=exc,
        )

    # 500 Internal server error
    if status_code == 500 or exc_name == "internalservererror":
        return ClassifiedLLMError(
            category=LLMErrorCategory.SERVER_ERROR,
            message=message,
            status_code=500,
            retryable=True,
            fallback_eligible=True,
            trip_circuit=True,
            provider=provider,
            model=model,
            original_error=exc,
        )

    return ClassifiedLLMError(
        category=LLMErrorCategory.UNAVAILABLE,
        message=message,
        status_code=status_code,
        retryable=False,
        fallback_eligible=False,
        trip_circuit=False,
        provider=provider,
        model=model,
        original_error=exc,
    )
