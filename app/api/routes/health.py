from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Response, status

from app.celery_app import celery_app
from app.config import settings
from app.database.connection import check_database_connection
from app.services.redis_service import check_redis_connection

router = APIRouter(tags=["Health"])


@router.get("/health", status_code=status.HTTP_200_OK)
def health_check() -> dict[str, Any]:
    """Lightweight liveness probe confirming the API process is responsive."""
    return {
        "status": "healthy",
        "service": settings.APP_NAME,
        "version": "0.1.0",
        "environment": settings.APP_ENV,
        "timestamp": datetime.now(UTC).isoformat(),
    }


@router.get("/ready")
def readiness_check(response: Response) -> dict[str, Any]:
    """Readiness probe verifying PostgreSQL, Redis, and optional Celery worker health."""
    checks: dict[str, dict[str, Any]] = {}

    try:
        db_ok = bool(check_database_connection())
        checks["database"] = {"status": "ok" if db_ok else "down"}
    except Exception:  # noqa: BLE001
        db_ok = False
        checks["database"] = {"status": "down", "error": "Database connectivity check failed."}

    try:
        redis_ok = bool(check_redis_connection())
        checks["redis"] = {"status": "ok" if redis_ok else "down"}
    except Exception:  # noqa: BLE001
        redis_ok = False
        checks["redis"] = {"status": "down", "error": "Redis connectivity check failed."}

    workers_ok = True
    if settings.READINESS_CHECK_WORKERS:
        try:
            insp = celery_app.control.inspect(timeout=1.5)
            ping_res = insp.ping() if insp is not None else None
            worker_count = len(ping_res) if isinstance(ping_res, dict) else 0
            workers_ok = worker_count > 0
            checks["celery_workers"] = {
                "status": "ok" if workers_ok else "down",
                "active_workers": worker_count,
            }
        except Exception:  # noqa: BLE001
            workers_ok = False
            checks["celery_workers"] = {"status": "down", "error": "Worker ping failed."}

    try:
        from app.services.llm.manager import llm_manager

        prov_name = (settings.LLM_PROVIDER or "").strip().lower()
        prov = llm_manager.get_provider(prov_name)
        if prov is None:
            checks["llm"] = {"status": "warning", "provider": prov_name, "detail": "Unsupported LLM_PROVIDER"}
        elif not prov.is_configured():
            checks["llm"] = {"status": "warning", "provider": prov_name, "detail": "LLM_API_KEY not configured"}
        else:
            model_id = (settings.LLM_MODEL or "").strip()
            if model_id:
                ok_mod, mod_reason = prov.validate_model(model_id)
                checks["llm"] = {
                    "status": "ok" if ok_mod else "warning",
                    "provider": prov_name,
                    "model": model_id,
                    **({"detail": mod_reason} if not ok_mod and mod_reason else {}),
                }
            else:
                checks["llm"] = {"status": "ok", "provider": prov_name}
    except Exception:  # noqa: BLE001
        checks["llm"] = {"status": "warning", "detail": "LLM validation check skipped."}

    all_ready = db_ok and redis_ok and workers_ok
    if not all_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if all_ready else "not_ready",
        "service": settings.APP_NAME,
        "timestamp": datetime.now(UTC).isoformat(),
        "checks": checks,
    }
