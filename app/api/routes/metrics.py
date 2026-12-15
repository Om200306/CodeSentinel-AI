import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.core.metrics import metrics_registry

router = APIRouter(tags=["Observability"])
_bearer = HTTPBearer(auto_error=False)


@router.get("/metrics", status_code=status.HTTP_200_OK)
def prometheus_metrics(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Response:
    """Expose Prometheus-formatted API, Celery, LLM, and dependency health metrics."""
    if not settings.METRICS_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Metrics endpoint is disabled.",
        )

    expected_token = settings.METRICS_AUTH_TOKEN.strip()
    if expected_token:
        supplied = credentials.credentials.strip() if credentials else ""
        if not supplied or not hmac.compare_digest(supplied, expected_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid metrics token.",
            )

    payload = metrics_registry.render_prometheus()
    return Response(
        content=payload,
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
