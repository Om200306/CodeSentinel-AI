import logging
import re
from typing import Any
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings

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
            r"""(?i)\b(API_KEY|LLM_API_KEY|EMBEDDING_API_KEY|SECRET_KEY|JWT_SECRET_KEY|PASSWORD|SMTP_PASSWORD|AUTH_TOKEN|DATABASE_URL|GITHUB_TOKEN|GITHUB_OAUTH_CLIENT_SECRET|GITHUB_WEBHOOK_SECRET|GITHUB_APP_PRIVATE_KEY|GITHUB_TOKEN_ENCRYPTION_KEY|GROQ_API_KEY|GEMINI_API_KEY|OPENAI_API_KEY|ADMIN_VERIFICATION_TOKEN|ENROLLMENT_SECRET|RECOVERY_SECRET)\s*=\s*(['"]?)[^\s'"]{4,}\2"""
        ),
        r"\1=[REDACTED]",
    ),
)


def resolve_client_ip(request: Request) -> str:
    """Resolve caller IP safely, honoring proxy headers only when explicitly trusted."""
    if settings.TRUST_PROXY_HEADERS:
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if forwarded:
            return forwarded[:64]
    return (request.client.host if request.client else "unknown")[:64]


def _extract_origin(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return ""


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
        if request.url.path.startswith(("/auth", "/admin", "/api/v1/auth", "/api/v1/admin")):
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Pragma", "no-cache")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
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


ACCESS_COOKIE_NAME = "codesentinel_access_token"
REFRESH_COOKIE_NAME = "codesentinel_refresh_token"
ENROLL_COOKIE_NAME = "codesentinel_enroll_session"


class CsrfOriginMiddleware(BaseHTTPMiddleware):
    """Validate Origin/Referer on cookie-authenticated unsafe HTTP requests."""

    _UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
    _COOKIE_NAMES = (ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME)

    @staticmethod
    def _allowed_origins(request: Request) -> set[str]:
        origins: set[str] = set()
        for entry in settings.cors_origins_list:
            extracted = _extract_origin(entry)
            if extracted:
                origins.add(extracted)
        for entry in settings.allowed_redirect_origins:
            extracted = _extract_origin(entry)
            if extracted:
                origins.add(extracted)
        base_origin = _extract_origin(str(request.base_url))
        if base_origin:
            origins.add(base_origin)
        return origins

    async def dispatch(self, request: Request, call_next: Any):
        if (
            not settings.CSRF_PROTECTION_ENABLED
            or request.method not in self._UNSAFE_METHODS
            or request.url.path.startswith(("/webhooks", "/api/v1/webhooks"))
        ):
            return await call_next(request)

        auth_header = (request.headers.get("authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            return await call_next(request)

        has_auth_cookie = any(bool(request.cookies.get(name)) for name in self._COOKIE_NAMES)
        if not has_auth_cookie:
            return await call_next(request)

        origin_header = (request.headers.get("origin") or "").strip()
        referer_header = (request.headers.get("referer") or "").strip()
        request_origin = _extract_origin(origin_header) or _extract_origin(referer_header)

        if not request_origin:
            if settings.is_production:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF verification failed: Origin or Referer required."},
                )
            return await call_next(request)

        if request_origin not in self._allowed_origins(request):
            return JSONResponse(
                status_code=403,
                content={"detail": "CSRF verification failed: untrusted request origin."},
            )

        return await call_next(request)
