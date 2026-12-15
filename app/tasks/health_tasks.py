import logging
from datetime import UTC, datetime

from app.celery_app import celery_app
from app.database.session import SessionLocal
from app.services.job_service import job_service

logger = logging.getLogger(__name__)


@celery_app.task(
    name="codesentinel.tasks.ping",
    bind=True,
    autoretry_for=(),
)
def ping_task(self, payload: str = "pong") -> dict[str, str]:
    """Simple smoke-test task to verify Celery worker execution and JSON serialization."""
    logger.info("Executing ping_task task_id=%s", self.request.id)
    return {
        "status": "ok",
        "task_id": str(self.request.id or ""),
        "echo": payload,
        "timestamp": datetime.now(UTC).isoformat(),
    }


@celery_app.task(
    name="codesentinel.tasks.reap_stuck_jobs",
    bind=True,
    autoretry_for=(),
)
def reap_stuck_jobs_task(self, max_age_seconds: int | None = None) -> dict[str, object]:
    """Sweep stale active BackgroundJob records whose workers were lost."""
    db = SessionLocal()
    try:
        reaped = job_service.reap_stuck_jobs(db, max_age_seconds=max_age_seconds)
        if reaped:
            logger.warning("Reaped %d stuck background job(s): %s", len(reaped), reaped)
        return {
            "status": "ok",
            "reaped_count": len(reaped),
            "reaped_job_ids": reaped,
            "timestamp": datetime.now(UTC).isoformat(),
        }
    finally:
        db.close()
