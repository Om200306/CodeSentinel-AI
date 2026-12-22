import contextlib
import contextvars
import json
import logging
import traceback
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from app.config import settings
from app.core.security import SecretRedactingFilter, redact_secrets

_REQUEST_ID_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "codesentinel_request_id", default=None
)
_USER_ID_CTX: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "codesentinel_user_id", default=None
)
_JOB_ID_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "codesentinel_job_id", default=None
)
_REVIEW_ID_CTX: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "codesentinel_review_id", default=None
)
_ORG_ID_CTX: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "codesentinel_organization_id", default=None
)
_IP_ADDRESS_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "codesentinel_ip_address", default=None
)


def set_log_context(
    *,
    request_id: str | None = None,
    user_id: int | None = None,
    job_id: str | None = None,
    review_id: int | None = None,
    organization_id: int | None = None,
    ip_address: str | None = None,
) -> None:
    """Update active logging correlation fields in the current context."""
    if request_id is not None:
        _REQUEST_ID_CTX.set(request_id)
    if user_id is not None:
        _USER_ID_CTX.set(user_id)
    if job_id is not None:
        _JOB_ID_CTX.set(job_id)
    if review_id is not None:
        _REVIEW_ID_CTX.set(review_id)
    if organization_id is not None:
        _ORG_ID_CTX.set(organization_id)
    if ip_address is not None:
        _IP_ADDRESS_CTX.set(ip_address)


def get_log_context() -> dict[str, Any]:
    """Return current non-empty correlation IDs."""
    return {
        "request_id": _REQUEST_ID_CTX.get(),
        "user_id": _USER_ID_CTX.get(),
        "job_id": _JOB_ID_CTX.get(),
        "review_id": _REVIEW_ID_CTX.get(),
        "organization_id": _ORG_ID_CTX.get(),
        "ip_address": _IP_ADDRESS_CTX.get(),
    }


@contextlib.contextmanager
def log_context(
    *,
    request_id: str | None = None,
    user_id: int | None = None,
    job_id: str | None = None,
    review_id: int | None = None,
    organization_id: int | None = None,
    ip_address: str | None = None,
) -> Iterator[None]:
    """Temporarily bind correlation IDs onto logs emitted within this block."""
    tokens: list[tuple[contextvars.ContextVar[Any], contextvars.Token[Any]]] = []
    if request_id is not None:
        tokens.append((_REQUEST_ID_CTX, _REQUEST_ID_CTX.set(request_id)))
    if user_id is not None:
        tokens.append((_USER_ID_CTX, _USER_ID_CTX.set(user_id)))
    if job_id is not None:
        tokens.append((_JOB_ID_CTX, _JOB_ID_CTX.set(job_id)))
    if review_id is not None:
        tokens.append((_REVIEW_ID_CTX, _REVIEW_ID_CTX.set(review_id)))
    if organization_id is not None:
        tokens.append((_ORG_ID_CTX, _ORG_ID_CTX.set(organization_id)))
    if ip_address is not None:
        tokens.append((_IP_ADDRESS_CTX, _IP_ADDRESS_CTX.set(ip_address)))
    try:
        yield
    finally:
        for var, tok in reversed(tokens):
            var.reset(tok)


class ContextEnrichingFilter(logging.Filter):
    """Inject active request/user/job/review correlation IDs onto every LogRecord."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = get_log_context()
        for key, val in ctx.items():
            if getattr(record, key, None) is None:
                setattr(record, key, val)
        return True


class StructuredJsonFormatter(logging.Formatter):
    """Emit single-line JSON server logs with scrubbed messages and stack traces."""

    def format(self, record: logging.LogRecord) -> str:
        message = redact_secrets(record.getMessage())
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        for key in ("request_id", "user_id", "organization_id", "job_id", "review_id"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val

        if record.exc_info:
            tb_text = "".join(traceback.format_exception(*record.exc_info))
            payload["exception"] = redact_secrets(tb_text)

        return json.dumps(payload, ensure_ascii=False)


def configure_logging() -> None:
    """Configure root logging with secret redaction, correlation IDs, and JSON/text formatting."""
    root = logging.getLogger()
    level_name = (settings.LOG_LEVEL or "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    root.setLevel(level)

    if not root.handlers:
        handler = logging.StreamHandler()
        root.addHandler(handler)

    use_json = (settings.LOG_FORMAT or "json").strip().lower() == "json"
    formatter: logging.Formatter = (
        StructuredJsonFormatter()
        if use_json
        else logging.Formatter(
            "[%(asctime)s] %(levelname)s %(name)s "
            "[req=%(request_id)s user=%(user_id)s job=%(job_id)s review=%(review_id)s] "
            "%(message)s"
        )
    )

    for handler in root.handlers:
        handler.setFormatter(formatter)
        if not any(isinstance(f, ContextEnrichingFilter) for f in handler.filters):
            handler.addFilter(ContextEnrichingFilter())
        if not any(isinstance(f, SecretRedactingFilter) for f in handler.filters):
            handler.addFilter(SecretRedactingFilter())

    if not any(isinstance(f, ContextEnrichingFilter) for f in root.filters):
        root.addFilter(ContextEnrichingFilter())
    if not any(isinstance(f, SecretRedactingFilter) for f in root.filters):
        root.addFilter(SecretRedactingFilter())
