import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    authorize_repository_target,
    get_current_user,
    get_user_github_token,
    resolve_repo_github_token,
)
from app.database.session import get_db
from app.models import User
from app.schemas.cross_file import CrossFileAnalysisResult
from app.schemas.intelligence import (
    CrossFileReviewRequest,
    RepositoryArchitectureResponse,
    RepositoryContextRequest,
    SemanticSearchRequest,
    SemanticSearchResponse,
)
from app.schemas.repository_context import RepositoryContext
from app.services.authorization_service import PERM_INTELLIGENCE_READ, PERM_REVIEW_RUN
from app.services.codebase_recommendation_service import codebase_recommendation_service
from app.services.cross_file_analyzer import cross_file_analyzer
from app.services.github_service import github_services, github_token_scope
from app.services.rag_service import rag_service
from app.services.repository_context_service import repository_context_service

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/intelligence",
    tags=["Repository Intelligence"],
)


def _require_ad_hoc_developer(current_user: User) -> None:
    if current_user.role not in ("admin", "developer"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions for this operation.",
        )


@router.post(
    "/context",
    response_model=RepositoryContext,
    status_code=status.HTTP_200_OK,
)
def generate_repository_context(
    request: RepositoryContextRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Build structured RepositoryContext from submitted files or a GitHub branch."""
    required_perm = PERM_REVIEW_RUN if request.index_for_rag else PERM_INTELLIGENCE_READ
    full_name = (
        f"{request.owner}/{request.repo_name}"
        if request.owner and request.repo_name
        else (request.repository if request.repository != "local/repository" else None)
    )
    repo, _ = authorize_repository_target(
        db,
        current_user=current_user,
        repository_id=request.repository_id,
        full_name=full_name,
        permission=required_perm,
        require_active_repo=request.index_for_rag,
        require_found=(request.repository_id is not None),
    )
    if repo is None or repo.organization_id is None:
        _require_ad_hoc_developer(current_user)

    try:
        target_repo_id: int | None = repo.id if repo is not None else None
        if request.files:
            raw_files = [f.model_dump() for f in request.files]
            ctx = repository_context_service.build_context_from_files(
                repository=repo.full_name if repo is not None else request.repository,
                branch=request.branch,
                commit_sha=request.commit_sha,
                files=raw_files,
            )
            files_to_index = raw_files
        else:
            if not request.owner or not request.repo_name:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="owner and repo_name are required.")
            scoped_token = resolve_repo_github_token(
                db,
                repo=repo,
                fallback_gh_token=gh_token,
                required_capability="contents",
                required_level="read",
            )
            with github_token_scope(scoped_token):
                snapshot = github_services.get_repository_snapshot(
                    owner=request.owner,
                    repo_name=request.repo_name,
                    branch_name=request.branch,
                )
            files_to_index = snapshot["files"]
            ctx = repository_context_service.build_context_from_files(
                repository=snapshot["full_name"],
                branch=snapshot["branch"],
                commit_sha=snapshot["commit_sha"],
                files=files_to_index,
                manifests=snapshot.get("manifests", []),
            )

        if request.index_for_rag and files_to_index:
            if target_repo_id is None and request.repository != "local/repository":
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Authorized repository '{ctx.repository}' not found for RAG indexing.",
                )
            rag_service.index_files(
                repository_name=ctx.repository,
                branch=ctx.branch,
                commit_sha=ctx.commit_sha,
                files=files_to_index,
                organization_id=repo.organization_id if repo is not None else None,
                repository_id=target_repo_id,
                db=db,
            )

        return ctx
    except HTTPException:
        raise
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception('detail="Failed to generate repository context."')
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate repository context.",
        ) from exc


@router.get(
    "/repositories/{repository_id}/architecture",
    response_model=RepositoryArchitectureResponse,
    status_code=status.HTTP_200_OK,
)
def get_repository_architecture(
    repository_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
    branch: Annotated[str, Query(min_length=1, max_length=255)] = "main",
):
    """Retrieve repository architecture summary, dependency counts, and conventions."""
    repo, _ = authorize_repository_target(
        db,
        current_user=current_user,
        repository_id=repository_id,
        permission=PERM_INTELLIGENCE_READ,
        require_found=True,
    )
    if repo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found.")
    scoped_token = resolve_repo_github_token(
        db,
        repo=repo,
        fallback_gh_token=gh_token,
        required_capability="contents",
        required_level="read",
    )
    try:
        if "/" not in repo.full_name:
            raise ValueError(f"Invalid repository full_name: {repo.full_name}")
        owner, repo_name = repo.full_name.split("/", 1)
        with github_token_scope(scoped_token):
            snapshot = github_services.get_repository_snapshot(
                owner=owner,
                repo_name=repo_name,
                branch_name=branch,
            )
        ctx = repository_context_service.build_context_from_files(
            repository=snapshot["full_name"],
            branch=snapshot["branch"],
            commit_sha=snapshot["commit_sha"],
            files=snapshot["files"],
            manifests=snapshot.get("manifests", []),
        )
        conventions = codebase_recommendation_service.extract_conventions(
            ctx, files=snapshot["files"]
        )
        edge_count = sum(len(v) for v in ctx.dependency_graph.edges.values())
        return RepositoryArchitectureResponse(
            repository_id=repo.id,
            full_name=repo.full_name,
            branch=ctx.branch,
            commit_sha=ctx.commit_sha,
            languages=ctx.languages,
            frameworks=ctx.frameworks,
            key_directories=ctx.key_directories,
            entry_points=ctx.entry_points,
            components=ctx.components,
            architecture_summary=ctx.architecture_summary,
            conventions=conventions,
            dependency_edges_count=edge_count,
            context=ctx,
        )
    except HTTPException:
        raise
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception('detail="Failed to retrieve repository architecture."')
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve repository architecture.",
        ) from exc


@router.post(
    "/search",
    response_model=SemanticSearchResponse,
    status_code=status.HTTP_200_OK,
)
def semantic_code_search(
    request: SemanticSearchRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Run commit- and repository-isolated semantic code search for authorized repositories."""
    repo, _ = authorize_repository_target(
        db,
        current_user=current_user,
        repository_id=request.repository_id,
        full_name=request.repository_name,
        permission=PERM_INTELLIGENCE_READ,
        require_found=True,
    )
    if repo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found.")

    try:
        repo_name = repo.full_name
        raw_files = [f.model_dump() for f in request.files] if request.files else []
        if raw_files:
            if repo.organization_id is not None:
                authorize_repository_target(
                    db,
                    current_user=current_user,
                    repository_id=repo.id,
                    permission=PERM_REVIEW_RUN,
                    require_active_repo=True,
                    require_found=True,
                )
            elif current_user.role not in ("admin", "developer"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Insufficient permissions to index repository files.",
                )
            rag_service.index_files(
                repository_name=repo_name,
                branch=request.branch,
                commit_sha=request.commit_sha,
                files=raw_files,
                organization_id=repo.organization_id,
                repository_id=repo.id,
                db=db,
            )

        if request.focus_files and raw_files:
            ctx = repository_context_service.build_context_from_files(
                repository=repo_name,
                branch=request.branch,
                commit_sha=request.commit_sha,
                files=raw_files,
            )
            results = rag_service.retrieve_related_context(
                ctx=ctx,
                focus_files=request.focus_files,
                query=request.query,
                top_k=request.top_k,
                db=db,
                repository_id=repo.id,
                organization_id=repo.organization_id,
            )
        else:
            results = rag_service.search(
                repository_name=repo_name,
                commit_sha=request.commit_sha,
                query=request.query,
                top_k=request.top_k,
                db=db,
                repository_id=repo.id,
                organization_id=repo.organization_id,
            )

        return SemanticSearchResponse(
            repository_name=repo_name,
            commit_sha=request.commit_sha,
            query=request.query,
            total=len(results),
            results=results,
        )
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Semantic search failed due to database error.",
        ) from exc


@router.post(
    "/cross-file-review",
    response_model=CrossFileAnalysisResult,
    status_code=status.HTTP_200_OK,
)
def run_cross_file_review(
    request: CrossFileReviewRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Analyze cross-file bugs, security taints, conventions, and codebase recommendations."""
    full_name = (
        f"{request.owner}/{request.repo_name}"
        if request.owner and request.repo_name
        else (request.repository if request.repository != "local/repository" else None)
    )
    repo, _ = authorize_repository_target(
        db,
        current_user=current_user,
        repository_id=request.repository_id,
        full_name=full_name,
        permission=PERM_REVIEW_RUN,
        require_active_repo=True,
        require_found=(request.repository_id is not None),
    )
    if repo is None or repo.organization_id is None:
        _require_ad_hoc_developer(current_user)

    try:
        if request.files:
            raw_files = [f.model_dump() for f in request.files]
            ctx = repository_context_service.build_context_from_files(
                repository=repo.full_name if repo is not None else request.repository,
                branch=request.branch,
                commit_sha=request.commit_sha,
                files=raw_files,
            )
        else:
            if not request.owner or not request.repo_name:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="owner and repo_name are required.")
            scoped_token = resolve_repo_github_token(
                db,
                repo=repo,
                fallback_gh_token=gh_token,
                required_capability="contents",
                required_level="read",
            )
            with github_token_scope(scoped_token):
                snapshot = github_services.get_repository_snapshot(
                    owner=request.owner,
                    repo_name=request.repo_name,
                    branch_name=request.branch,
                )
            raw_files = snapshot["files"]
            ctx = repository_context_service.build_context_from_files(
                repository=snapshot["full_name"],
                branch=snapshot["branch"],
                commit_sha=snapshot["commit_sha"],
                files=raw_files,
                manifests=snapshot.get("manifests", []),
            )

        return cross_file_analyzer.analyze_repository(
            ctx=ctx,
            files=raw_files,
            focus_files=request.focus_files,
        )
    except HTTPException:
        raise
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception('detail="Cross-file review failed."')
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Cross-file review failed.",
        ) from exc
