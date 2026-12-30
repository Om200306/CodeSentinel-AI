import hashlib
import logging
import math
import threading
import time
from collections import defaultdict, deque
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.core.security import ACCESS_COOKIE_NAME, resolve_client_ip
from app.services.redis_service import get_redis_client

logger = logging.getLogger(__name__)

_EXEMPT_PATHS: frozenset[str] = frozenset({
    "/",
    "/health",
    "/ready",
    "/metrics",
    "/docs",
    "/redoc",
    "/openapi.json",
})

_REVIEW_PREFIXES: tuple[str, ...] = (
    "/review/",
    "/api/v1/review/",
    "/jobs/repository-review",
    "/jobs/pull-request-review",
    "/api/v1/jobs/repository-review",
    "/api/v1/jobs/pull-request-review",
    "/github/pull-request/review",
    "/api/v1/github/pull-request/review",
    "/intelligence/",
    "/api/v1/intelligence/",
)

_AUTH_PREFIXES: tuple[str, ...] = (
    "/auth/",
    "/api/v1/auth/",
    "/invitations/",
    "/api/v1/invitations/",
)

_ADMIN_VERIFY_PREFIXES: tuple[str, ...] = (
    "/admin/verification/",
    "/api/v1/admin/verification/",
    "/admin/passkeys/enrollment/",
    "/api/v1/admin/passkeys/enrollment/",
    "/admin/users",
    "/api/v1/admin/users",
)

_ADMIN_AUTH_PREFIXES: tuple[str, ...] = (
    "/admin/auth/",
    "/api/v1/admin/auth/",
    "/admin/passkeys/register/",
    "/api/v1/admin/passkeys/register/",
    "/admin/passkeys/enrollment/bind",
    "/api/v1/admin/passkeys/enrollment/bind",
)


class DistributedRateLimiter:
    """Redis-backed fixed-window rate limiter with in-memory fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._memory_windows: dict[str, deque[float]] = defaultdict(deque)

    def reset_memory(self) -> None:
        """Clear process-local fallback counters (useful in tests)."""
        with self._lock:
            self._memory_windows.clear()

    def check_limit(
        self,
        *,
        key: str,
        limit: int,
        window_seconds: int = 60,
    ) -> tuple[bool, int, int, int]:
        """Check and increment request count.

        Returns ``(allowed, limit, remaining, reset_epoch_seconds)``.
        """
        now = time.time()
        window_bucket = int(now // window_seconds)
        reset_at = (window_bucket + 1) * window_seconds
        redis_key = f"codesentinel:ratelimit:{key}:{window_bucket}"

        client = None
        try:
            client = get_redis_client()
            pipe = client.pipeline()
            pipe.incr(redis_key, 1)
            pipe.expire(redis_key, window_seconds + 5)
            count_raw, _ = pipe.execute()
            count = int(count_raw)
            allowed = count <= limit
            remaining = max(0, limit - count)
            return allowed, limit, remaining, reset_at
        except (RedisError, RuntimeError, ValueError) as exc:
            logger.debug("Redis rate-limiter fallback active for key=%s: %s", key, exc)
            is_critical_admin = key.startswith(("admin_auth:", "admin_verify:")) and settings.is_production
            if not settings.RATE_LIMIT_FAIL_OPEN or is_critical_admin:
                return False, limit, 0, reset_at
            return self._check_memory(key=key, limit=limit, window_seconds=window_seconds, now=now)
        finally:
            if client is not None:
                client.close()

    def _check_memory(
        self,
        *,
        key: str,
        limit: int,
        window_seconds: int,
        now: float,
    ) -> tuple[bool, int, int, int]:
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._memory_windows[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                reset_at = math.ceil(bucket[0] + window_seconds)
                return False, limit, 0, reset_at
            bucket.append(now)
            remaining = max(0, limit - len(bucket))
            reset_at = math.ceil(now + window_seconds)
            return True, limit, remaining, reset_at


rate_limiter = DistributedRateLimiter()


def _resolve_rate_limit_subject(request: Request) -> str:
    auth_header = (request.headers.get("authorization") or "").strip()
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    elif request.cookies.get(ACCESS_COOKIE_NAME):
        token = (request.cookies.get(ACCESS_COOKIE_NAME) or "").strip()

    if token:
        if token.count(".") == 2:
            from app.services.auth_service import auth_service

            try:
                payload = auth_service.decode_access_token(token)
                return f"user:{payload['sub']}"
            except ValueError:
                pass
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        return f"tok:{digest}"

    return f"ip:{resolve_client_ip(request)}"


def _resolve_tier_and_limit(path: str, method: str) -> tuple[str, int]:
    if path.startswith(_ADMIN_AUTH_PREFIXES):
        return "admin_auth", max(1, int(settings.RATE_LIMIT_ADMIN_AUTH_PER_MINUTE))
    if method in {"POST", "PUT", "PATCH", "DELETE"} and path.startswith(_ADMIN_VERIFY_PREFIXES):
        return "admin_verify", max(1, int(settings.RATE_LIMIT_ADMIN_VERIFY_PER_MINUTE))
    if path.startswith(_AUTH_PREFIXES):
        return "auth", max(1, int(settings.RATE_LIMIT_AUTH_PER_MINUTE))
    if method in {"POST", "PUT", "PATCH"} and path.startswith(_REVIEW_PREFIXES):
        return "review", max(1, int(settings.RATE_LIMIT_REVIEW_PER_MINUTE))
    return "default", max(1, int(settings.RATE_LIMIT_DEFAULT_PER_MINUTE))


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Apply distributed Redis-backed rate limiting with standard X-RateLimit headers."""

    def __init__(self, app: Any, *, limiter: DistributedRateLimiter | None = None) -> None:
        super().__init__(app)
        self.limiter = limiter or rate_limiter

    async def dispatch(self, request: Request, call_next: Any):
        if not settings.RATE_LIMIT_ENABLED or request.method == "OPTIONS":
            return await call_next(request)

        path = request.url.path
        if path in _EXEMPT_PATHS:
            return await call_next(request)

        tier, limit = _resolve_tier_and_limit(path, request.method)
        subject = _resolve_rate_limit_subject(request)
        allowed, max_limit, remaining, reset_at = self.limiter.check_limit(
            key=f"{tier}:{subject}",
            limit=limit,
            window_seconds=60,
        )

        if not allowed:
            retry_after = max(1, reset_at - int(time.time()))
            request_id = getattr(request.state, "request_id", None)
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "Rate limit exceeded. Please retry later.",
                    "error": {
                        "code": "rate_limit_exceeded",
                        "message": "Rate limit exceeded. Please retry later.",
                        "status_code": 429,
                        "request_id": request_id,
                    },
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(max_limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(reset_at),
                },
            )

        response = await call_next(request)
        response.headers.setdefault("X-RateLimit-Limit", str(max_limit))
        response.headers.setdefault("X-RateLimit-Remaining", str(remaining))
        response.headers.setdefault("X-RateLimit-Reset", str(reset_at))
        return response
