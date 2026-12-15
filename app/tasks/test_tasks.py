import logging
import time
from typing import Any

from app.celery_app import celery_app
from app.core.logging import log_context
from app.core.metrics import metrics_registry
from app.database.session import SessionLocal
from app.models import Review, TestExecution
from app.services.job_service import TERMINAL_JOB_STATUSES, job_service
from app.services.test_runner import PythonDockerTestRunner
from app.tasks.review_tasks import _handle_task_exception

logger = logging.getLogger(__name__)


@celery_app.task(
    name="codesentinel.tasks.run_sandbox_tests",
    bind=True,
    max_retries=2,
)
def run_sandbox_tests_task(
    self,
    *,
    files: list[dict[str, Any]],
    generated_tests: list[dict[str, Any]],
    review_id: int | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Execute generated tests inside the Phase 9 Docker sandbox and persist results."""
    task_id = str(self.request.id or "")
    started = time.monotonic()
    current_stage = "Executing Docker tests"
    db = SessionLocal()

    with log_context(job_id=task_id, user_id=user_id, review_id=review_id):
        try:
            existing_job = job_service.get_job_raw(db, task_id)
            if existing_job is not None and existing_job.status in TERMINAL_JOB_STATUSES:
                return existing_job.result or {"status": existing_job.status}

            job_service.mark_started(db, task_id, stage=current_stage, progress=80)
            job_service.update_progress(db, task_id, stage=current_stage)

            runner = PythonDockerTestRunner()
            result = runner.run_tests(
                files=files,
                generated_tests=generated_tests,
            )

            if review_id is not None:
                review = db.get(Review, review_id)
                if review is None:
                    raise LookupError(f"Review not found: {review_id}")
                if user_id is not None:
                    owner_id = (
                        review.pull_request.repository.user_id
                        if review.pull_request is not None
                        else (review.repository.user_id if review.repository is not None else None)
                    )
                    if owner_id != user_id:
                        raise PermissionError("Not authorized to attach test execution to this review.")

                current_stage = "Saving results to PostgreSQL"
                job_service.update_progress(db, task_id, stage=current_stage)

                execution = TestExecution(
                    review_id=review.id,
                    framework="pytest",
                    status=str(result.get("status", "unknown")).lower(),
                    duration_seconds=result.get("duration_seconds"),
                    results=result,
                )
                db.add(execution)
                db.commit()

            job_service.mark_success(
                db,
                task_id,
                review_id=review_id,
                result=result,
            )
            metrics_registry.record_celery_task(
                task_name="codesentinel.tasks.run_sandbox_tests",
                status="success",
                duration_seconds=time.monotonic() - started,
            )
            return result
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            metrics_registry.record_celery_task(
                task_name="codesentinel.tasks.run_sandbox_tests",
                status="failure",
                duration_seconds=time.monotonic() - started,
            )
            _handle_task_exception(self, db, task_id, current_stage, exc)
        finally:
            db.close()
