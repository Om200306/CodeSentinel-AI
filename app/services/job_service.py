import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import BackgroundJob, Repository
from app.services.authorization_service import PERM_JOB_READ, authorization_service
from app.services.organization_service import organization_service
from app.services.redis_service import get_redis_client

logger = logging.getLogger(__name__)
DLQ_REDIS_KEY = "codesentinel:celery:dlq"
DLQ_MAX_ENTRIES = 500

ACTIVE_JOB_STATUSES: tuple[str, ...] = ("PENDING", "STARTED", "PROGRESS", "RETRY")
TERMINAL_JOB_STATUSES: tuple[str, ...] = ("SUCCESS", "FAILURE")
VALID_JOB_STATUSES: tuple[str, ...] = ACTIVE_JOB_STATUSES + TERMINAL_JOB_STATUSES

STAGE_PROGRESS_MAP: dict[str, int] = {
    "Initializing review": 0,
    "Fetching repository data": 10,
    "Fetching pull request changes": 15,
    "Running static analysis": 25,
    "Running security analysis": 40,
    "Running AI review": 55,
    "Running multi-agent analysis": 55,
    "Generating tests": 70,
    "Executing Docker tests": 80,
    "Generating final report": 90,
    "Saving results to PostgreSQL": 95,
    "Completed": 100,
}

MAX_ERROR_LENGTH = 2000


def _sanitize_error(message: str) -> str:
    cleaned = message.strip()
    if len(cleaned) > MAX_ERROR_LENGTH:
        return cleaned[: MAX_ERROR_LENGTH - 3] + "..."
    return cleaned


class JobService:
    """Service for persisting, deduplicating, and querying background review jobs."""

    @staticmethod
    def build_dedup_key(
        task_type: str,
        user_id: int,
        owner: str,
        repo_name: str,
        branch: str | None = None,
        pull_number: int | None = None,
        repository_id: int | None = None,
    ) -> str:
        """Build a deterministic deduplication key for active review jobs."""
        if repository_id is not None:
            if pull_number is not None:
                return f"{task_type}:repo:{repository_id}:pr:{pull_number}"
            branch_name = (branch or "main").strip()
            return f"{task_type}:repo:{repository_id}:branch:{branch_name}"
        repo_slug = f"{owner.strip().lower()}/{repo_name.strip().lower()}"
        if pull_number is not None:
            return f"{task_type}:{user_id}:{repo_slug}:pr:{pull_number}"
        branch_name = (branch or "main").strip()
        return f"{task_type}:{user_id}:{repo_slug}:branch:{branch_name}"

    def get_active_job_by_dedup_key(
        self,
        db: Session,
        dedup_key: str,
    ) -> BackgroundJob | None:
        """Return an active job matching dedup_key, if one exists."""
        return db.scalar(
            select(BackgroundJob).where(
                BackgroundJob.dedup_key == dedup_key,
                BackgroundJob.status.in_(ACTIVE_JOB_STATUSES),
            )
        )

    def create_job(
        self,
        db: Session,
        *,
        task_id: str,
        task_type: str,
        user_id: int,
        payload: dict[str, Any],
        dedup_key: str | None = None,
        organization_id: int | None = None,
        repository_id: int | None = None,
        pull_request_id: int | None = None,
        initial_stage: str = "Initializing review",
    ) -> tuple[BackgroundJob, bool]:
        """Create a PENDING background job or return an existing active duplicate."""
        if dedup_key:
            existing = self.get_active_job_by_dedup_key(db, dedup_key)
            if existing is not None:
                return existing, False

        job = BackgroundJob(
            task_id=task_id,
            task_type=task_type,
            user_id=user_id,
            organization_id=organization_id,
            repository_id=repository_id,
            pull_request_id=pull_request_id,
            dedup_key=dedup_key,
            status="PENDING",
            current_stage=initial_stage,
            progress=STAGE_PROGRESS_MAP.get(initial_stage),
            payload=payload,
        )

        try:
            db.add(job)
            db.commit()
            db.refresh(job)
            return job, True
        except IntegrityError:
            db.rollback()
            if dedup_key:
                existing = self.get_active_job_by_dedup_key(db, dedup_key)
                if existing is not None:
                    return existing, False
            raise
        except Exception:
            db.rollback()
            raise

    def mark_started(
        self,
        db: Session,
        task_id: str,
        *,
        stage: str = "Initializing review",
        progress: int | None = None,
    ) -> BackgroundJob | None:
        """Transition a job to STARTED and record started_at."""
        try:
            job = self._get_by_task_id(db, task_id)
            if job is None:
                return None

            job.status = "STARTED"
            job.current_stage = stage
            job.progress = (
                progress if progress is not None else STAGE_PROGRESS_MAP.get(stage)
            )
            if job.started_at is None:
                job.started_at = datetime.now(UTC)

            db.commit()
            db.refresh(job)
            return job
        except Exception:
            db.rollback()
            raise

    def update_progress(
        self,
        db: Session,
        task_id: str,
        *,
        stage: str,
        progress: int | None = None,
        repository_id: int | None = None,
        pull_request_id: int | None = None,
    ) -> BackgroundJob | None:
        """Update job status to PROGRESS when a measurable stage starts or completes."""
        try:
            job = self._get_by_task_id(db, task_id)
            if job is None:
                return None

            job.status = "PROGRESS"
            job.current_stage = stage
            resolved_progress = (
                progress if progress is not None else STAGE_PROGRESS_MAP.get(stage)
            )
            if resolved_progress is not None:
                job.progress = max(0, min(100, resolved_progress))
            if job.started_at is None:
                job.started_at = datetime.now(UTC)
            if repository_id is not None:
                job.repository_id = repository_id
            if pull_request_id is not None:
                job.pull_request_id = pull_request_id

            db.commit()
            db.refresh(job)
            return job
        except Exception:
            db.rollback()
            raise

    def mark_retry(
        self,
        db: Session,
        task_id: str,
        *,
        stage: str,
        error_message: str,
    ) -> BackgroundJob | None:
        """Transition a job to RETRY with a sanitized error message."""
        try:
            job = self._get_by_task_id(db, task_id)
            if job is None:
                return None

            job.status = "RETRY"
            job.current_stage = stage
            job.error_message = _sanitize_error(error_message)
            db.commit()
            db.refresh(job)
            return job
        except Exception:
            db.rollback()
            raise

    def mark_success(
        self,
        db: Session,
        task_id: str,
        *,
        review_id: int | None = None,
        repository_id: int | None = None,
        pull_request_id: int | None = None,
        result: dict[str, Any] | None = None,
    ) -> BackgroundJob | None:
        """Transition a job to SUCCESS and link its persisted review ID."""
        try:
            job = self._get_by_task_id(db, task_id)
            if job is None:
                return None

            now = datetime.now(UTC)
            job.status = "SUCCESS"
            job.current_stage = "Completed"
            job.progress = 100
            job.error_message = None
            if job.started_at is None:
                job.started_at = now
            job.completed_at = now
            if review_id is not None:
                job.review_id = review_id
            if repository_id is not None:
                job.repository_id = repository_id
            if pull_request_id is not None:
                job.pull_request_id = pull_request_id
            if result is not None:
                job.result = result

            db.commit()
            db.refresh(job)
            return job
        except Exception:
            db.rollback()
            raise

    def mark_failure(
        self,
        db: Session,
        task_id: str,
        *,
        error_message: str,
        stage: str | None = None,
        review_id: int | None = None,
        repository_id: int | None = None,
        pull_request_id: int | None = None,
        result: dict[str, Any] | None = None,
    ) -> BackgroundJob | None:
        """Transition a job to FAILURE and store a sanitized error message."""
        try:
            job = self._get_by_task_id(db, task_id)
            if job is None:
                return None

            now = datetime.now(UTC)
            job.status = "FAILURE"
            if stage is not None:
                job.current_stage = stage
            if job.started_at is None:
                job.started_at = now
            job.completed_at = now
            job.error_message = _sanitize_error(error_message)
            if review_id is not None:
                job.review_id = review_id
            if repository_id is not None:
                job.repository_id = repository_id
            if pull_request_id is not None:
                job.pull_request_id = pull_request_id
            if result is not None:
                job.result = result

            db.commit()
            db.refresh(job)
            return job
        except Exception:
            db.rollback()
            raise

    def get_job_by_task_id(
        self,
        db: Session,
        task_id: str,
        user_id: int,
    ) -> BackgroundJob:
        """Retrieve a job by Celery task_id after checking repository RBAC or legacy ownership."""
        job = self._get_by_task_id(db, task_id)
        if job is None:
            raise LookupError("Background job not found.")
        if job.repository_id is not None:
            repo = db.get(Repository, job.repository_id)
            if repo is not None and repo.organization_id is not None:
                authorization_service.check_repo_permission(
                    db,
                    user_id=user_id,
                    repository_id=repo.id,
                    permission=PERM_JOB_READ,
                )
                return job
        if job.user_id != user_id:
            raise PermissionError("Not authorized to access this background job.")
        return job

    def list_jobs(
        self,
        db: Session,
        user_id: int,
        *,
        organization_id: int | None = None,
        repository_id: int | None = None,
        status: str | None = None,
        task_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[BackgroundJob], int]:
        """List paginated background jobs visible to user_id with optional org/repo filters."""
        if organization_id is not None:
            organization_service.get_active_org_and_membership(
                db, org_id=organization_id, user_id=user_id
            )
        if repository_id is not None:
            repo = db.get(Repository, repository_id)
            if repo is None:
                raise LookupError("Repository not found.")
            if repo.organization_id is not None:
                if organization_id is not None and repo.organization_id != organization_id:
                    raise LookupError("Repository not found in this organization.")
                authorization_service.check_repo_permission(
                    db,
                    user_id=user_id,
                    repository_id=repo.id,
                    permission=PERM_JOB_READ,
                )
            else:
                if repo.user_id != user_id:
                    raise PermissionError("Not authorized to access this repository.")
            filters = [BackgroundJob.repository_id == repository_id]
        else:
            accessible_repo_subq = select(Repository.id).where(
                authorization_service.accessible_repository_filter(
                    user_id=user_id,
                    organization_id=organization_id,
                )
            )
            if organization_id is not None:
                filters = [
                    BackgroundJob.organization_id == organization_id,
                    BackgroundJob.repository_id.in_(accessible_repo_subq),
                ]
            else:
                filters = [
                    or_(
                        BackgroundJob.repository_id.in_(accessible_repo_subq),
                        and_(
                            BackgroundJob.repository_id.is_(None),
                            BackgroundJob.organization_id.is_(None),
                            BackgroundJob.user_id == user_id,
                        ),
                    )
                ]

        if status is not None:
            normalized_status = status.strip().upper()
            if normalized_status not in VALID_JOB_STATUSES:
                raise ValueError(f"Unsupported job status filter: {status}")
            filters.append(BackgroundJob.status == normalized_status)

        if task_type is not None:
            filters.append(BackgroundJob.task_type == task_type.strip())

        total = db.scalar(
            select(func.count(BackgroundJob.id)).where(*filters)
        ) or 0

        items = list(
            db.scalars(
                select(BackgroundJob)
                .where(*filters)
                .order_by(BackgroundJob.created_at.desc(), BackgroundJob.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        return items, total

    @staticmethod
    def get_job_raw(db: Session, task_id: str) -> BackgroundJob | None:
        """Fetch BackgroundJob by task_id without ownership check (for internal worker use)."""
        return db.scalar(
            select(BackgroundJob).where(BackgroundJob.task_id == task_id)
        )

    @staticmethod
    def push_dead_letter(
        *,
        task_id: str,
        task_name: str,
        error_message: str,
        stage: str | None = None,
    ) -> None:
        """Record a permanently failed task into a bounded Redis dead-letter list."""
        entry = json.dumps(
            {
                "task_id": task_id,
                "task_name": task_name,
                "stage": stage,
                "error_message": _sanitize_error(error_message),
                "failed_at": datetime.now(UTC).isoformat(),
            },
            ensure_ascii=False,
        )
        client = None
        try:
            client = get_redis_client()
            pipe = client.pipeline()
            pipe.lpush(DLQ_REDIS_KEY, entry)
            pipe.ltrim(DLQ_REDIS_KEY, 0, DLQ_MAX_ENTRIES - 1)
            pipe.execute()
        except (RedisError, RuntimeError) as exc:
            logger.debug("Skipping Redis DLQ push for task_id=%s: %s", task_id, exc)
        finally:
            if client is not None:
                client.close()

    @staticmethod
    def get_dead_letter_entries(limit: int = 20) -> tuple[int, list[dict[str, Any]]]:
        """Return (total_dlq_length, recent_entries) from Redis dead-letter queue."""
        client = None
        try:
            client = get_redis_client()
            total = int(client.llen(DLQ_REDIS_KEY))
            raw_items = client.lrange(DLQ_REDIS_KEY, 0, max(0, limit - 1))
            parsed: list[dict[str, Any]] = []
            for raw in raw_items:
                try:
                    parsed.append(json.loads(raw))
                except ValueError:
                    parsed.append({"raw": str(raw)})
            return total, parsed
        except (RedisError, RuntimeError):
            return 0, []
        finally:
            if client is not None:
                client.close()

    def reap_stuck_jobs(
        self,
        db: Session,
        *,
        max_age_seconds: int | None = None,
    ) -> list[str]:
        """Mark stale active jobs as FAILURE so dead workers do not block deduplication."""
        timeout_sec = (
            max_age_seconds
            if max_age_seconds is not None
            else max(60, int(settings.JOB_STUCK_TIMEOUT_SECONDS))
        )
        now = datetime.now(UTC)
        cutoff = now - timedelta(seconds=timeout_sec)

        stuck_jobs = list(
            db.scalars(
                select(BackgroundJob).where(
                    BackgroundJob.status.in_(ACTIVE_JOB_STATUSES),
                    or_(
                        BackgroundJob.started_at <= cutoff,
                        (BackgroundJob.started_at.is_(None)) & (BackgroundJob.created_at <= cutoff),
                    ),
                )
            ).all()
        )
        if not stuck_jobs:
            return []

        reaped_ids: list[str] = []
        try:
            for job in stuck_jobs:
                job.status = "FAILURE"
                job.completed_at = now
                job.error_message = (
                    f"Job timed out or worker was lost after {timeout_sec}s without completion."
                )
                reaped_ids.append(job.task_id)
            db.commit()
        except Exception:
            db.rollback()
            raise

        for job in stuck_jobs:
            self.push_dead_letter(
                task_id=job.task_id,
                task_name=job.task_type,
                error_message=job.error_message or "Stuck job reaped",
                stage=job.current_stage,
            )
        return reaped_ids

    def get_job_health_summary(self, db: Session) -> dict[str, Any]:
        """Return aggregate job counts by status, stuck count, and DLQ length."""
        rows = db.execute(
            select(BackgroundJob.status, func.count(BackgroundJob.id)).group_by(BackgroundJob.status)
        ).all()
        counts = {status_name: 0 for status_name in VALID_JOB_STATUSES}
        for status_name, count in rows:
            counts[str(status_name)] = int(count)

        cutoff = datetime.now(UTC) - timedelta(
            seconds=max(60, int(settings.JOB_STUCK_TIMEOUT_SECONDS))
        )
        stuck_count = int(
            db.scalar(
                select(func.count(BackgroundJob.id)).where(
                    BackgroundJob.status.in_(ACTIVE_JOB_STATUSES),
                    or_(
                        BackgroundJob.started_at <= cutoff,
                        (BackgroundJob.started_at.is_(None)) & (BackgroundJob.created_at <= cutoff),
                    ),
                )
            )
            or 0
        )
        dlq_len, dlq_recent = self.get_dead_letter_entries(limit=10)
        return {
            "counts_by_status": counts,
            "active_jobs": sum(counts[s] for s in ACTIVE_JOB_STATUSES),
            "stuck_jobs": stuck_count,
            "dlq_length": dlq_len,
            "dlq_recent": dlq_recent,
        }

    @staticmethod
    def _get_by_task_id(db: Session, task_id: str) -> BackgroundJob | None:
        return db.scalar(
            select(BackgroundJob).where(BackgroundJob.task_id == task_id)
        )


job_service = JobService()
