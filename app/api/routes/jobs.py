import logging
from typing import Annotated
from uuid import uuid4

from celery.result import AsyncResult
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import authorize_repository_target, get_current_user
from app.api.routes.history import build_review_detail_response
from app.celery_app import celery_app
from app.database.session import get_db
from app.models import BackgroundJob, User
from app.schemas.jobs import (
    JobResultResponse,
    JobStatusResponse,
    JobSubmissionResponse,
    PaginatedJobsResponse,
    PullRequestReviewJobRequest,
    RepositoryReviewJobRequest,
)
from app.services.audit_service import audit_service
from app.services.authorization_service import PERM_REVIEW_RUN
from app.services.job_service import ACTIVE_JOB_STATUSES, job_service
from app.services.review_history_service import review_history_service
from app.tasks.review_tasks import pull_request_review_task, repository_review_task

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/jobs",
    tags=["Background Jobs"],
)


def _sync_active_job_from_celery(job: BackgroundJob) -> tuple[str, str | None, int | None]:
    """Overlay transient Celery PROGRESS state when ahead of DB without failing on Redis outages."""
    job_status = job.status
    stage = job.current_stage
    progress = job.progress

    if job_status not in ACTIVE_JOB_STATUSES:
        return job_status, stage, progress

    try:
        async_result = AsyncResult(job.task_id, app=celery_app)
        celery_state = async_result.state
        if celery_state == "PROGRESS" and isinstance(async_result.info, dict):
            stage = async_result.info.get("stage", stage)
            progress = async_result.info.get("progress", progress)
            job_status = "PROGRESS"
        elif celery_state == "STARTED" and job_status == "PENDING":
            job_status = "STARTED"
    except Exception as exc:  # noqa: BLE001
        # Keep PostgreSQL state as the resilient source of truth if Redis is unreachable.
        logger.debug("Skipping live Celery state sync for task_id=%s: %s", job.task_id, exc)

    return job_status, stage, progress


def _submit_review_job(
    *,
    db: Session,
    current_user: User,
    task_type: str,
    dedup_key: str,
    payload: dict,
    celery_task,
    task_kwargs: dict,
    queued_message: str,
    organization_id: int | None = None,
    repository_id: int | None = None,
) -> JobSubmissionResponse:
    task_id = str(uuid4())
    try:
        job, created = job_service.create_job(
            db=db,
            task_id=task_id,
            task_type=task_type,
            user_id=current_user.id,
            organization_id=organization_id,
            repository_id=repository_id,
            payload=payload,
            dedup_key=dedup_key,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create background job.",
        ) from exc

    if not created:
        return JobSubmissionResponse(
            job_id=job.task_id,
            status=job.status,
            message="An identical review job is already in progress.",
            task_type=job.task_type,
            deduplicated=True,
        )

    try:
        celery_task.apply_async(kwargs=task_kwargs, task_id=task_id)
    except Exception as exc:
        logger.error("Failed to enqueue %s task_id=%s: %s", task_type, task_id, exc)
        try:
            job_service.mark_failure(
                db=db,
                task_id=task_id,
                error_message="Failed to enqueue background task.",
                stage="Initializing review",
            )
        except SQLAlchemyError:
            pass
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Background task queue is unavailable.",
        ) from exc

    if organization_id is not None:
        audit_service.record_audit_event(
            db,
            actor_user_id=current_user.id,
            organization_id=organization_id,
            repository_id=repository_id,
            action="job.submitted",
            target_type="background_job",
            target_id=job.task_id,
            metadata={"task_type": task_type},
        )
        db.commit()

    return JobSubmissionResponse(
        job_id=job.task_id,
        status=job.status,
        message=queued_message,
        task_type=job.task_type,
        deduplicated=False,
    )


def _authorize_job_repo(
    db: Session,
    *,
    current_user: User,
    repository_id: int | None,
    owner: str,
    repo_name: str,
):
    repo, _ = authorize_repository_target(
        db,
        current_user=current_user,
        repository_id=repository_id,
        full_name=f"{owner}/{repo_name}",
        permission=PERM_REVIEW_RUN,
        require_active_repo=True,
        require_found=(repository_id is not None),
        legacy_missing_as_permission_error=True,
    )
    if (repo is None or repo.organization_id is None) and current_user.role not in ("admin", "developer"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for this operation.",
            )
    return repo


@router.post(
    "/repository-review",
    response_model=JobSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_repository_review(
    request: RepositoryReviewJobRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Enqueue an asynchronous repository code review job."""
    repo = _authorize_job_repo(
        db,
        current_user=current_user,
        repository_id=request.repository_id,
        owner=request.owner,
        repo_name=request.repo_name,
    )
    mt_repo_id = repo.id if repo is not None and repo.organization_id is not None else None
    dedup_key = job_service.build_dedup_key(
        task_type="repository_review",
        user_id=current_user.id,
        owner=request.owner,
        repo_name=request.repo_name,
        branch=request.branch,
        repository_id=mt_repo_id,
    )
    return _submit_review_job(
        db=db,
        current_user=current_user,
        task_type="repository_review",
        dedup_key=dedup_key,
        organization_id=repo.organization_id if repo is not None else None,
        repository_id=repo.id if repo is not None else None,
        payload={
            "owner": request.owner,
            "repo_name": request.repo_name,
            "branch": request.branch,
            **({"organization_id": repo.organization_id} if repo and repo.organization_id is not None else {}),
            **({"repository_id": repo.id} if repo is not None else {}),
        },
        celery_task=repository_review_task,
        task_kwargs={
            "owner": request.owner,
            "repo_name": request.repo_name,
            "branch": request.branch,
            "user_id": current_user.id,
            **({"organization_id": repo.organization_id, "repository_id": repo.id} if repo is not None and repo.organization_id is not None else {}),
            **({"enable_multi_agent": True} if request.enable_multi_agent else {}),
            **({"generate_tests": False} if not request.generate_tests else {}),
        },
        queued_message="Repository review job submitted.",
    )


@router.post(
    "/pull-request-review",
    response_model=JobSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_pull_request_review(
    request: PullRequestReviewJobRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Enqueue an asynchronous pull request code review job."""
    repo = _authorize_job_repo(
        db,
        current_user=current_user,
        repository_id=request.repository_id,
        owner=request.owner,
        repo_name=request.repo_name,
    )
    mt_repo_id = repo.id if repo is not None and repo.organization_id is not None else None
    dedup_key = job_service.build_dedup_key(
        task_type="pull_request_review",
        user_id=current_user.id,
        owner=request.owner,
        repo_name=request.repo_name,
        pull_number=request.pull_number,
        repository_id=mt_repo_id,
    )
    return _submit_review_job(
        db=db,
        current_user=current_user,
        task_type="pull_request_review",
        dedup_key=dedup_key,
        organization_id=repo.organization_id if repo is not None else None,
        repository_id=repo.id if repo is not None else None,
        payload={
            "owner": request.owner,
            "repo_name": request.repo_name,
            "pull_number": request.pull_number,
            **({"organization_id": repo.organization_id} if repo and repo.organization_id is not None else {}),
            **({"repository_id": repo.id} if repo is not None else {}),
        },
        celery_task=pull_request_review_task,
        task_kwargs={
            "owner": request.owner,
            "repo_name": request.repo_name,
            "pull_number": request.pull_number,
            "user_id": current_user.id,
            **({"organization_id": repo.organization_id, "repository_id": repo.id} if repo is not None and repo.organization_id is not None else {}),
            **({"enable_multi_agent": True} if request.enable_multi_agent else {}),
        },
        queued_message="Pull request review job submitted.",
    )


@router.get(
    "",
    response_model=PaginatedJobsResponse,
    status_code=status.HTTP_200_OK,
)
def list_jobs(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    organization_id: Annotated[int | None, Query()] = None,
    repository_id: Annotated[int | None, Query()] = None,
    job_status: Annotated[str | None, Query(alias="status")] = None,
    task_type: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List paginated background jobs accessible to the authenticated user."""
    try:
        items, total = job_service.list_jobs(
            db=db,
            user_id=current_user.id,
            organization_id=organization_id,
            repository_id=repository_id,
            status=job_status,
            task_type=task_type,
            limit=limit,
            offset=offset,
        )
        return PaginatedJobsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[JobStatusResponse.model_validate(item) for item in items],
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve background jobs.",
        ) from exc


@router.get(
    "/{job_id}",
    response_model=JobStatusResponse,
    status_code=status.HTTP_200_OK,
)
def get_job_status(
    job_id: str,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Retrieve current status, stage, progress, and review ID for a job."""
    try:
        job = job_service.get_job_by_task_id(
            db=db,
            task_id=job_id,
            user_id=current_user.id,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve background job status.",
        ) from exc

    resolved_status, stage, progress = _sync_active_job_from_celery(job)
    return JobStatusResponse(
        job_id=job.task_id,
        task_type=job.task_type,
        status=resolved_status,
        current_stage=stage,
        progress=progress,
        error_message=job.error_message,
        review_id=job.review_id,
        repository_id=job.repository_id,
        pull_request_id=job.pull_request_id,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
    )


@router.get(
    "/{job_id}/result",
    response_model=JobResultResponse,
    status_code=status.HTTP_200_OK,
)
def get_job_result(
    job_id: str,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Retrieve the completed review result or current running/failure status for a job."""
    try:
        job = job_service.get_job_by_task_id(
            db=db,
            task_id=job_id,
            user_id=current_user.id,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve background job result.",
        ) from exc

    resolved_status, stage, progress = _sync_active_job_from_celery(job)

    if resolved_status in ACTIVE_JOB_STATUSES:
        response.status_code = status.HTTP_202_ACCEPTED
        return JobResultResponse(
            job_id=job.task_id,
            task_type=job.task_type,
            status=resolved_status,
            current_stage=stage,
            progress=progress,
            message="Job is still in progress.",
            review_id=job.review_id,
        )



    review_detail = None
    if job.review_id is not None:
        try:
            review = review_history_service.get_review_detail(
                db=db,
                review_id=job.review_id,
                user_id=current_user.id,
            )
            review_detail = build_review_detail_response(review)
        except (LookupError, PermissionError):
            review_detail = None

    if resolved_status == "FAILURE":
        return JobResultResponse(
            job_id=job.task_id,
            task_type=job.task_type,
            status=resolved_status,
            current_stage=stage,
            progress=progress,
            message="Job failed.",
            error_message=job.error_message,
            review_id=job.review_id,
            result=job.result,
            review=review_detail,
        )

    return JobResultResponse(
        job_id=job.task_id,
        task_type=job.task_type,
        status=resolved_status,
        current_stage=stage,
        progress=progress,
        message="Job completed successfully.",
        review_id=job.review_id,
        result=job.result,
        review=review_detail,
    )
