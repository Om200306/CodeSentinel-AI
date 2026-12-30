import logging
from typing import Any

from celery import Celery
from celery.signals import after_setup_logger, after_setup_task_logger, task_failure
from kombu import Queue

from app.config import settings
from app.core.logging import configure_logging

logger = logging.getLogger(__name__)

DEFAULT_TASK_RETRY_POLICY: dict[str, Any] = {
    "max_retries": 3,
    "retry_backoff": True,
    "retry_backoff_max": 120,
    "retry_jitter": True,
}

CELERY_QUEUES: tuple[Queue, ...] = (
    Queue("reviews"),
    Queue("sandbox"),
    Queue("health"),
    Queue("emails"),
    Queue("celery"),
)


def create_celery_app() -> Celery:
    """Create and configure the CodeSentinel Celery application."""
    broker_url = settings.effective_celery_broker_url
    result_backend = settings.effective_celery_result_backend

    if not broker_url:
        raise RuntimeError("Celery broker URL (REDIS_URL / CELERY_BROKER_URL) is not configured.")
    if not result_backend:
        raise RuntimeError(
            "Celery result backend (REDIS_URL / CELERY_RESULT_BACKEND) is not configured."
        )

    app = Celery(
        "codesentinel",
        broker=broker_url,
        backend=result_backend,
        include=[
            "app.tasks.email_tasks",
            "app.tasks.health_tasks",
            "app.tasks.review_tasks",
            "app.tasks.test_tasks",
        ],
    )

    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_default_queue="reviews",
        task_queues=CELERY_QUEUES,
        task_routes={
            "codesentinel.tasks.repository_review": {"queue": "reviews"},
            "codesentinel.tasks.pull_request_review": {"queue": "reviews"},
            "codesentinel.tasks.run_sandbox_tests": {"queue": "sandbox"},
            "codesentinel.tasks.ping": {"queue": "health"},
            "codesentinel.tasks.reap_stuck_jobs": {"queue": "health"},
            "codesentinel.tasks.send_admin_verification_email": {"queue": "emails"},
            "codesentinel.tasks.send_admin_recovery_alert": {"queue": "emails"},
            "codesentinel.tasks.expire_stale_admin_verifications": {"queue": "health"},
        },
        task_track_started=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_cancel_long_running_tasks_on_connection_loss=True,
        worker_concurrency=settings.CELERY_WORKER_CONCURRENCY,
        worker_prefetch_multiplier=1,
        worker_max_tasks_per_child=max(1, int(settings.CELERY_MAX_TASKS_PER_CHILD)),
        task_soft_time_limit=settings.CELERY_TASK_SOFT_TIME_LIMIT,
        task_time_limit=settings.CELERY_TASK_TIME_LIMIT,
        result_expires=settings.CELERY_RESULT_EXPIRES,
        broker_connection_retry_on_startup=True,
        broker_connection_max_retries=10,
        broker_transport_options={
            "visibility_timeout": 3600,
            "socket_connect_timeout": 5,
            "socket_timeout": 5,
            "health_check_interval": 30,
        },
        result_backend_transport_options={
            "retry_policy": {"timeout": 5.0},
        },
        beat_schedule={
            "reap-stuck-jobs-every-5m": {
                "task": "codesentinel.tasks.reap_stuck_jobs",
                "schedule": 300.0,
            },
            "expire-stale-admin-verifications-every-5m": {
                "task": "codesentinel.tasks.expire_stale_admin_verifications",
                "schedule": 300.0,
            },
        },
        worker_hijack_root_logger=False,
        worker_log_format=(
            "[%(asctime)s: %(levelname)s/%(processName)s] %(message)s"
        ),
        worker_task_log_format=(
            "[%(asctime)s: %(levelname)s/%(processName)s] "
            "[%(task_name)s(%(task_id)s)] %(message)s"
        ),
    )

    return app


@after_setup_logger.connect
@after_setup_task_logger.connect
def _configure_worker_logging(logger: logging.Logger, **_kwargs: Any) -> None:
    """Ensure Celery worker and task loggers use structured, secret-redacted logging."""
    configure_logging()
    level = getattr(logging, settings.CELERY_LOG_LEVEL.upper(), logging.INFO)
    logger.setLevel(level)


@task_failure.connect
def _on_celery_task_failure(
    task_id: str | None = None,
    exception: BaseException | None = None,
    sender: Any = None,
    **_kwargs: Any,
) -> None:
    """Record permanently failed Celery tasks in the Redis dead-letter list."""
    if not task_id:
        return
    try:
        from app.services.job_service import job_service

        task_name = getattr(sender, "name", str(sender or "unknown"))
        if task_name.startswith("codesentinel.tasks.send_admin_"):
            logger.error("Admin security email task %s failed (payload redacted).", task_id)
            return
        job_service.push_dead_letter(
            task_id=str(task_id),
            task_name=task_name,
            error_message=str(exception or "Task failed"),
        )
    except Exception:  # noqa: BLE001
        logger.debug("Failed to record DLQ entry on task_failure signal for %s", task_id)


celery_app = create_celery_app()
