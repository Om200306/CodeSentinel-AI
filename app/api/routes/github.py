from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from github import GithubException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    get_current_user,
    get_user_github_token,
    require_developer,
)
from app.database.session import get_db
from app.models import User
from app.schemas.github import (
    GitHubPullRequestSummary,
    PullRequestListRequest,
    RepositoryRequest,
    SourceCodeResource,
)
from app.schemas.pr_review import (
    PRReviewApprovalRequest,
    PRReviewPublishResponse,
    PRReviewRequest,
)
from app.services.github_service import github_services, github_token_scope
from app.services.pr_analysis_service import analysis_service
from app.services.pr_review_service import fetch_pull_request as fetch_pr
from app.services.pr_review_service import publish_review
from app.services.repository_service import repository_service
from app.services.review_history_service import review_history_service

router = APIRouter(
    prefix="/github",
    tags=["Github"],
)


@router.get("/connection")
def verify_connection(
    _current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Verify GitHub connection for the authenticated user."""
    try:
        with github_token_scope(gh_token):
            return github_services.verify_connection()
    except GithubException as error:
        raise HTTPException(
            status_code=error.status,
            detail="Git-Hub Authentication Failed",
        ) from error
    except RuntimeError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        ) from error


@router.post("/repository")
def get_repos(
    request: RepositoryRequest,
    _current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Get repository details scoped to the authenticated user's GitHub permissions."""
    try:
        with github_token_scope(gh_token):
            return github_services.get_repo_detail(
                request.owner,
                request.repo_name,
            )
    except GithubException as error:
        raise HTTPException(
            status_code=error.status,
            detail=str(error),
        ) from error


@router.post("/branches")
def get_branches(
    request: RepositoryRequest,
    _current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Get list of branches from a repository."""
    try:
        with github_token_scope(gh_token):
            return github_services.get_branches_detail(
                request.owner,
                request.repo_name,
            )
    except GithubException as e:
        raise HTTPException(
            status_code=e.status,
            detail=str(e),
        ) from e


@router.post("/files")
def get_files(
    request: SourceCodeResource,
    _current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Get source code files from a branch."""
    try:
        with github_token_scope(gh_token):
            files = github_services.get_source_file(
                request.owner,
                request.repo_name,
                request.branch,
            )

        return {
            "repository": f"{request.owner}/{request.repo_name}",
            "branch": request.branch,
            "total_files": len(files),
            "files": files,
        }
    except GithubException as e:
        raise HTTPException(
            status_code=e.status,
            detail=str(e),
        ) from e


@router.post(
    "/pull-requests",
    response_model=list[GitHubPullRequestSummary],
)
def list_github_pull_requests(
    request: PullRequestListRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """List GitHub pull requests for a repository with local review status."""
    try:
        with github_token_scope(gh_token):
            pulls = github_services.list_pull_requests(
                owner=request.owner,
                repo_name=request.repo_name,
                state=request.state,
                limit=request.limit,
            )
        if not pulls:
            return []

        status_map = review_history_service.get_pr_review_status_map(
            db=db,
            user_id=current_user.id,
            github_repo_id=pulls[0]["github_repo_id"],
        )
        return [
            GitHubPullRequestSummary(
                **pr,
                **status_map.get(pr["number"], {}),
            )
            for pr in pulls
        ]
    except GithubException as e:
        raise HTTPException(
            status_code=e.status,
            detail=str(e),
        ) from e


@router.post("/pull-request")
def fetch_pull_request(
    request: PRReviewRequest,
    _current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Fetch pull request metadata and changed files."""
    try:
        with github_token_scope(gh_token):
            return fetch_pr(
                owner=request.owner,
                repo_name=request.repo_name,
                pull_number=request.pull_number,
            )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail="Failed to fetch pull request",
        ) from exc


@router.post("/pull-request/review")
def review_pull_request(
    request: PRReviewRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Analyze a pull request, persist review history, and return the saved review ID."""
    try:
        with github_token_scope(gh_token):
            pr_data = fetch_pr(
                owner=request.owner,
                repo_name=request.repo_name,
                pull_number=request.pull_number,
            )

            result = analysis_service.analyze_pull_request(pr_data)

            repository = repository_service.register_repository(
                db=db,
                owner=request.owner,
                repo_name=request.repo_name,
                user=current_user,
            )

        saved = review_history_service.save_review(
            db=db,
            pr_data=pr_data,
            report=result.get("report", {}),
            review_comments=result.get("review_comments", []),
            repository=repository,
        )

        return {
            "review_id": saved["review_id"],
            "pull_request_id": saved["pull_request_id"],
            "repository_id": saved["repository_id"],
            "owner": request.owner,
            "repo_name": request.repo_name,
            "pull_number": request.pull_number,
            "title": pr_data["title"],
            "base_branch": pr_data["base_branch"],
            "head_branch": pr_data["head_branch"],
            "head_sha": pr_data["head_sha"],
            "review": result,
        }
    except LookupError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=500,
            detail="Failed to persist pull request review.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail="PR review failed",
        ) from exc


@router.post(
    "/pull-request/publish-review",
    response_model=PRReviewPublishResponse,
)
def publish_pull_request_review(
    request: PRReviewApprovalRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Publish a human-approved review to GitHub and update review history."""
    try:
        # Verify ownership of any referenced review record BEFORE calling GitHub.
        if request.db_review_id is not None:
            try:
                review_history_service.get_review_detail(
                    db=db,
                    review_id=request.db_review_id,
                    user_id=current_user.id,
                )
            except LookupError as exc:
                raise HTTPException(
                    status_code=404,
                    detail="Referenced review record not found.",
                ) from exc
            except PermissionError as exc:
                raise HTTPException(
                    status_code=403,
                    detail=str(exc),
                ) from exc

        with github_token_scope(gh_token):
            repository = repository_service.register_repository(
                db=db,
                owner=request.owner,
                repo_name=request.repo_name,
                user=current_user,
            )

            result = publish_review(
                owner=request.owner,
                repo_name=request.repo_name,
                pull_number=request.pull_number,
                event=request.event,
                body=request.body,
                comments=[
                    comment.model_dump()
                    for comment in request.comments
                ],
                expected_head_sha=request.head_sha,
            )

        db_review_id = None
        db_status = None
        try:
            updated = review_history_service.mark_review_published(
                db=db,
                github_review_id=result["review_id"],
                review_url=result["review_url"],
                review_id=request.db_review_id,
                repository_id=repository.id,
                pull_number=request.pull_number,
                head_sha=request.head_sha,
                mark_comments_published=bool(request.comments),
            )
            db_review_id = updated.id
            db_status = updated.status
        except LookupError:
            if request.db_review_id is not None:
                raise HTTPException(
                    status_code=404,
                    detail="Referenced review record not found.",
                )

        return {
            **result,
            "db_review_id": db_review_id,
            "db_status": db_status,
        }
    except HTTPException:
        raise
    except LookupError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=500,
            detail="Review was published on GitHub, but failed to update database history.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail="Failed to publish GitHub review",
        ) from exc
