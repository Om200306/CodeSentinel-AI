import asyncio
import logging
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.core.logging import log_context
from app.core.security import resolve_client_ip

logger = logging.getLogger(__name__)


def build_error_payload(
    *,
    status_code: int,
    code: str,
    message: str,
    request_id: str | None = None,
    details: Any = None,
) -> dict[str, Any]:
    """Build a consistent error response preserving FastAPI's 'detail' contract."""
    error_obj: dict[str, Any] = {
        "code": code,
        "message": message,
        "status_code": status_code,
        "request_id": request_id,
    }
    if details is not None:
        error_obj["details"] = details
    return {
        "detail": details if (status_code == 422 and details is not None) else message,
        "error": error_obj,
    }


class RequestContextAndTimeoutMiddleware(BaseHTTPMiddleware):
    """Assign X-Request-ID correlation IDs and enforce per-request execution timeouts."""

    def __init__(self, app: Any, *, timeout_seconds: float | None = None) -> None:
        super().__init__(app)
        self.timeout_seconds = timeout_seconds

    async def dispatch(self, request: Request, call_next: Any):
        incoming_id = (request.headers.get("x-request-id") or "").strip()
        request_id = incoming_id[:64] if incoming_id else str(uuid4())
        request.state.request_id = request_id

        timeout = (
            self.timeout_seconds
            if self.timeout_seconds is not None
            else float(settings.REQUEST_TIMEOUT_SECONDS)
        )

        client_ip = resolve_client_ip(request)
        with log_context(request_id=request_id, ip_address=client_ip):
            try:
                if timeout > 0:
                    response = await asyncio.wait_for(call_next(request), timeout=timeout)
                else:
                    response = await call_next(request)
            except TimeoutError:
                logger.error(
                    "Request timed out after %.1fs: %s %s request_id=%s",
                    timeout,
                    request.method,
                    request.url.path,
                    request_id,
                )
                response = JSONResponse(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    content=build_error_payload(
                        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                        code="request_timeout",
                        message="Request timed out while processing.",
                        request_id=request_id,
                    ),
                )

        response.headers.setdefault("X-Request-ID", request_id)
        return response


def register_exception_handlers(app: FastAPI) -> None:
    """Register unified exception handlers across the FastAPI application."""

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        message = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                status_code=exc.status_code,
                code=f"http_{exc.status_code}",
                message=message,
                request_id=request_id,
                details=exc.detail if not isinstance(exc.detail, str) else None,
            ),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        errors = exc.errors()
        first_msg = (
            str(errors[0].get("msg"))
            if errors and isinstance(errors[0], dict) and errors[0].get("msg")
            else "Request validation failed."
        )
        sanitized_errors = [
            {
                "loc": err.get("loc"),
                "msg": err.get("msg"),
                "type": err.get("type"),
            }
            for err in errors
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=build_error_payload(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                code="validation_error",
                message=first_msg,
                request_id=request_id,
                details=sanitized_errors,
            ),
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, _exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.exception(
            "Unhandled API error: %s %s request_id=%s",
            request.method,
            request.url.path,
            request_id,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=build_error_payload(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                code="internal_server_error",
                message="An unexpected internal error occurred.",
                request_id=request_id,
            ),
        )
