from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    get_current_user,
    get_user_github_token,
    require_developer,
)
from app.database.session import get_db
from app.models import Repository, User
from app.schemas.github import RepositoryRequest
from app.schemas.history import (
    DashboardSummaryResponse,
    FindingHistoryItem,
    PaginatedPullRequestsResponse,
    PaginatedRepositoriesResponse,
    PaginatedReviewsResponse,
    PullRequestHistoryItem,
    RepositoryHistoryItem,
    ReviewCommentHistoryItem,
    ReviewDetailResponse,
    ReviewHistoryItem,
    TestExecutionHistoryItem,
)
from app.services.github_service import github_token_scope
from app.services.repository_service import repository_service
from app.services.review_history_service import review_history_service

router = APIRouter(
    prefix="/history",
    tags=["Review History"],
)


def build_review_detail_response(review) -> ReviewDetailResponse:
    """Convert an eager-loaded Review ORM model into ReviewDetailResponse."""
    static_findings = [
        FindingHistoryItem.model_validate(f)
        for f in review.findings
        if f.source == "static"
    ]
    ai_findings = [
        FindingHistoryItem.model_validate(f)
        for f in review.findings
        if f.source == "ai"
    ]

    return ReviewDetailResponse(
        id=review.id,
        pull_request_id=review.pull_request_id,
        repository_id=review.repository_id,
        review_type=review.review_type,
        branch=review.branch,
        head_sha=review.head_sha,
        status=review.status,
        overall_risk=review.overall_risk,
        summary=review.summary,
        github_review_id=review.github_review_id,
        github_review_url=review.github_review_url,
        published_at=review.published_at,
        created_at=review.created_at,
        pull_request=(
            PullRequestHistoryItem.model_validate(review.pull_request)
            if review.pull_request is not None
            else None
        ),
        static_findings=static_findings,
        ai_findings=ai_findings,
        review_comments=[
            ReviewCommentHistoryItem.model_validate(c) for c in review.comments
        ],
        test_executions=[
            TestExecutionHistoryItem.model_validate(t)
            for t in review.test_executions
        ],
        report=review.report,
    )


@router.get(
    "/dashboard",
    response_model=DashboardSummaryResponse,
    status_code=status.HTTP_200_OK,
)
def get_dashboard_summary(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    organization_id: Annotated[int | None, Query()] = None,
):
    """Return aggregated dashboard metrics and recent reviews for the current user."""
    try:
        summary = review_history_service.get_dashboard_summary(
            db=db,
            user_id=current_user.id,
            organization_id=organization_id,
        )
        return DashboardSummaryResponse(**summary)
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
            detail="Failed to retrieve dashboard summary.",
        ) from exc


@router.post(
    "/repositories",
    response_model=RepositoryHistoryItem,
    status_code=status.HTTP_200_OK,
)
def register_repository(
    request: RepositoryRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Register or update a legacy GitHub repository using authenticated GitHub API metadata."""
    norm_full_name = f"{request.owner}/{request.repo_name}".strip().lower()
    org_repo = db.scalar(
        select(Repository).where(
            Repository.organization_id.is_not(None),
            Repository.status != "disconnected",
            func.lower(Repository.full_name) == norm_full_name,
        )
    )
    if org_repo is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Repository is managed under an organization. Use organization repository connection endpoints.",
        )
    try:
        with github_token_scope(gh_token):
            repo = repository_service.register_repository(
                db=db,
                owner=request.owner,
                repo_name=request.repo_name,
                user=current_user,
            )
        pr_counts = review_history_service.get_repository_pr_counts(db, [repo.id])
        item = RepositoryHistoryItem.model_validate(repo)
        return item.model_copy(
            update={"pull_request_count": pr_counts.get(repo.id, 0)}
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register repository.",
        ) from exc


@router.get(
    "/repositories",
    response_model=PaginatedRepositoriesResponse,
    status_code=status.HTTP_200_OK,
)
def list_repositories(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    organization_id: Annotated[int | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Return paginated repositories accessible to the authenticated user."""
    try:
        items, total = review_history_service.list_repositories(
            db=db,
            user_id=current_user.id,
            organization_id=organization_id,
            limit=limit,
            offset=offset,
        )
        pr_counts = review_history_service.get_repository_pr_counts(
            db,
            [item.id for item in items],
        )
        return PaginatedRepositoriesResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[
                RepositoryHistoryItem.model_validate(item).model_copy(
                    update={"pull_request_count": pr_counts.get(item.id, 0)}
                )
                for item in items
            ],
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
            detail="Failed to retrieve repositories.",
        ) from exc


@router.get(
    "/pull-requests/{repository_id}",
    response_model=PaginatedPullRequestsResponse,
    status_code=status.HTTP_200_OK,
)
def list_pull_requests(
    repository_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Return paginated pull requests for an owned repository."""
    try:
        items, total = review_history_service.list_pull_requests(
            db=db,
            repository_id=repository_id,
            user_id=current_user.id,
            limit=limit,
            offset=offset,
        )
        return PaginatedPullRequestsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[PullRequestHistoryItem.model_validate(item) for item in items],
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
            detail="Failed to retrieve pull requests.",
        ) from exc


@router.get(
    "/reviews",
    response_model=PaginatedReviewsResponse,
    status_code=status.HTTP_200_OK,
)
def list_all_reviews(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    organization_id: Annotated[int | None, Query()] = None,
    repository_id: Annotated[int | None, Query()] = None,
    pull_request_id: Annotated[int | None, Query()] = None,
    review_type: Annotated[str | None, Query()] = None,
    review_status: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Return paginated review history across accessible repositories with optional filters."""
    try:
        items, total = review_history_service.list_all_reviews(
            db=db,
            user_id=current_user.id,
            organization_id=organization_id,
            repository_id=repository_id,
            pull_request_id=pull_request_id,
            review_type=review_type,
            status=review_status,
            limit=limit,
            offset=offset,
        )
        enriched = []
        for rev in items:
            repo_obj = rev.repository or (
                rev.pull_request.repository if rev.pull_request is not None else None
            )
            enriched.append(
                ReviewHistoryItem.model_validate(rev).model_copy(
                    update={
                        "repository_full_name": repo_obj.full_name if repo_obj else None,
                        "pull_request_number": rev.pull_request.number if rev.pull_request else None,
                        "pull_request_title": rev.pull_request.title if rev.pull_request else None,
                    }
                )
            )
        return PaginatedReviewsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=enriched,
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
            detail="Failed to retrieve reviews.",
        ) from exc


@router.get(
    "/reviews/{pull_request_id}",
    response_model=PaginatedReviewsResponse,
    status_code=status.HTTP_200_OK,
)
def list_reviews(
    pull_request_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Return paginated review history for an owned pull request."""
    try:
        items, total = review_history_service.list_reviews(
            db=db,
            pull_request_id=pull_request_id,
            user_id=current_user.id,
            limit=limit,
            offset=offset,
        )
        return PaginatedReviewsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[ReviewHistoryItem.model_validate(item) for item in items],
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
            detail="Failed to retrieve reviews.",
        ) from exc


@router.get(
    "/review/{review_id}",
    response_model=ReviewDetailResponse,
    status_code=status.HTTP_200_OK,
)
def get_review_detail(
    review_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Return complete details for one review owned by the authenticated user."""
    try:
        review = review_history_service.get_review_detail(
            db=db,
            review_id=review_id,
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
            detail="Failed to retrieve review details.",
        ) from exc

    return build_review_detail_response(review)
