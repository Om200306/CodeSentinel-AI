import logging
import re
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"gh[pousr]_[A-Za-z0-9_]{12,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{12,}"), "[REDACTED_GITHUB_PAT]"),
    (re.compile(r"gsk_[A-Za-z0-9]{12,}"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{12,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "[REDACTED_GEMINI_KEY]"),
    (
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
        "Bearer [REDACTED_TOKEN]",
    ),
    (
        re.compile(r"(?i)(postgresql(?:\+\w+)?|postgres|redis|rediss)://([^:\s/@]+):([^@\s/]+)@"),
        r"\1://\2:[REDACTED]@",
    ),
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(
            r"""(?i)\b(API_KEY|LLM_API_KEY|EMBEDDING_API_KEY|SECRET_KEY|JWT_SECRET_KEY|PASSWORD|AUTH_TOKEN|DATABASE_URL|GITHUB_TOKEN|GITHUB_OAUTH_CLIENT_SECRET|GROQ_API_KEY|GEMINI_API_KEY|OPENAI_API_KEY)\s*=\s*(['"]?)[^\s'"]{4,}\2"""
        ),
        r"\1=[REDACTED]",
    ),
)


def redact_secrets(text: str) -> str:
    """Scrub token, credential, and database password literals from text."""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts tokens and credentials before log emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def install_secret_log_filter() -> None:
    """Attach SecretRedactingFilter idempotently to the root logger and handlers."""
    root = logging.getLogger()
    if not any(isinstance(flt, SecretRedactingFilter) for flt in root.filters):
        root.addFilter(SecretRedactingFilter())


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach baseline HTTP security headers to all API responses."""

    def __init__(self, app: Any, *, enable_hsts: bool = False) -> None:
        super().__init__(app)
        self.enable_hsts = enable_hsts

    async def dispatch(self, request: Request, call_next: Any):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )
        if request.url.path.startswith(("/auth", "/admin")):
            response.headers.setdefault("Cache-Control", "no-store")
        if self.enable_hsts:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response


class RequestSizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject HTTP requests whose body exceeds max_bytes."""

    def __init__(self, app: Any, *, max_bytes: int = 5_242_880) -> None:
        super().__init__(app)
        self.max_bytes = max(1024, int(max_bytes))

    async def dispatch(self, request: Request, call_next: Any):
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > self.max_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request payload exceeds maximum allowed size."},
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header."},
                )

        if request.method in {"POST", "PUT", "PATCH"}:
            body = await request.body()
            if len(body) > self.max_bytes:
                return JSONResponse(
                    status_code=413,
                    content={"detail": "Request payload exceeds maximum allowed size."},
                )

        return await call_next(request)
