import logging
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.celery_app import celery_app
from app.core.logging import log_context, set_log_context
from app.core.metrics import metrics_registry
from app.database.session import SessionLocal
from app.models import PullRequest, Review, TestExecution
from app.services.authorization_service import PERM_TEST_RUN, authorization_service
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
    organization_id: int | None = None,
    repository_id: int | None = None,
) -> dict[str, Any]:
    """Execute generated tests inside the Docker sandbox with multi-tenant review authorization."""
    task_id = str(self.request.id or "")
    started = time.monotonic()
    current_stage = "Executing Docker tests"
    db = SessionLocal()

    with log_context(
        job_id=task_id,
        user_id=user_id,
        organization_id=organization_id,
        review_id=review_id,
    ):
        try:
            existing_job = job_service.get_job_raw(db, task_id)
            if existing_job is not None and existing_job.status in TERMINAL_JOB_STATUSES:
                return existing_job.result or {"status": existing_job.status}

            job_service.mark_started(db, task_id, stage=current_stage, progress=80)
            job_service.update_progress(db, task_id, stage=current_stage)

            review = None
            resolved_repo_id = repository_id or (existing_job.repository_id if existing_job else None)
            resolved_org_id = organization_id or (existing_job.organization_id if existing_job else None)

            if review_id is not None:
                review = db.scalar(
                    select(Review)
                    .options(
                        joinedload(Review.pull_request).joinedload(PullRequest.repository),
                        joinedload(Review.repository),
                    )
                    .where(Review.id == review_id)
                )
                if review is None:
                    raise LookupError(f"Review not found: {review_id}")
                repo = (
                    review.pull_request.repository
                    if review.pull_request is not None
                    else review.repository
                )
                if repo is not None:
                    resolved_repo_id = repo.id
                    if repo.organization_id is not None:
                        if resolved_org_id is not None and repo.organization_id != resolved_org_id:
                            raise PermissionError("Review repository organization mismatch.")
                        resolved_org_id = repo.organization_id
                        set_log_context(organization_id=resolved_org_id)
                        if user_id is not None:
                            authorization_service.check_repo_permission(
                                db,
                                user_id=user_id,
                                repository_id=repo.id,
                                permission=PERM_TEST_RUN,
                                require_active_repo=True,
                                use_cache=False,
                            )
                    elif user_id is not None and repo.user_id != user_id:
                        raise PermissionError(
                            "Not authorized to attach test execution to this review."
                        )

            runner = PythonDockerTestRunner()
            result = runner.run_tests(
                files=files,
                generated_tests=generated_tests,
            )

            if review is not None:
                if (
                    review.repository is not None
                    and review.repository.organization_id is not None
                    and user_id is not None
                ):
                    authorization_service.check_repo_permission(
                        db,
                        user_id=user_id,
                        repository_id=review.repository.id,
                        permission=PERM_TEST_RUN,
                        require_active_repo=True,
                        use_cache=False,
                    )

                current_stage = "Saving results to PostgreSQL"
                job_service.update_progress(
                    db,
                    task_id,
                    stage=current_stage,
                    repository_id=resolved_repo_id,
                )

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
                repository_id=resolved_repo_id,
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
