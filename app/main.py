from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path

from app.api.routes import (
    admin,
    admin_auth,
    admin_passkeys,
    admin_verification,
    auth,
    github,
    github_app,
    health,
    history,
    intelligence,
    invitations,
    jobs,
    me,
    memory,
    metrics,
    organizations,
    repositories,
    review,
    webhooks,
)
from app.config import settings
from app.core.logging import configure_logging
from app.core.metrics import MetricsMiddleware
from app.core.rate_limiter import RateLimitMiddleware
from app.core.reliability import (
    RequestContextAndTimeoutMiddleware,
    register_exception_handlers,
)
from app.core.security import (
    CsrfOriginMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
    install_secret_log_filter,
)

configure_logging()
install_secret_log_filter()
VERSION = Path("VERSION").read_text().strip() if Path("VERSION").exists() else "0.1.0"

if settings.SENTRY_DSN.strip():
    try:
        import sentry_sdk
        sentry_sdk.init(dsn=settings.SENTRY_DSN.strip(), environment=settings.APP_ENV)
    except ImportError:
        pass

app = FastAPI(
    title="CodeSentinel AI",
    description="CodeSentinel AI – Automated Code Review & Security Agent",
    version=VERSION,
)

register_exception_handlers(app)

# Middleware stack (added innermost -> outermost so CORS & security headers apply to all responses).
app.add_middleware(RateLimitMiddleware)
app.add_middleware(CsrfOriginMiddleware)
app.add_middleware(
    RequestSizeLimitMiddleware,
    max_bytes=settings.MAX_REQUEST_BODY_BYTES,
)
app.add_middleware(MetricsMiddleware)
app.add_middleware(RequestContextAndTimeoutMiddleware)
app.add_middleware(
    SecurityHeadersMiddleware,
    enable_hsts=settings.is_production,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)

_FEATURE_ROUTERS = (
    auth.router,
    me.router,
    admin_auth.router,
    admin_verification.router,
    admin_passkeys.router,
    admin.router,
    organizations.router,
    github_app.router,
    repositories.router,
    invitations.router,
    github.router,
    webhooks.router,
    review.router,
    history.router,
    jobs.router,
    memory.router,
    intelligence.router,
)

app.include_router(health.router)
app.include_router(metrics.router)

# Versioned API surface (/api/v1/*)
api_v1_router = APIRouter(prefix="/api/v1")
for feature_router in _FEATURE_ROUTERS:
    api_v1_router.include_router(feature_router)
app.include_router(api_v1_router)

# Backwards-compatible root routes preserved for existing dashboard & test clients.
for feature_router in _FEATURE_ROUTERS:
    app.include_router(feature_router)


@app.get("/")
def hello():
    "say Hello"
    return {
        "message": "CodeSentinel AI backend is running.",
        "status": "running",
        "api_versions": VERSION,
    }
