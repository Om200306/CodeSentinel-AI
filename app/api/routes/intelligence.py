import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    get_current_user,
    get_user_github_token,
    require_developer,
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
from app.services.codebase_recommendation_service import codebase_recommendation_service
from app.services.cross_file_analyzer import cross_file_analyzer
from app.services.github_service import github_services, github_token_scope
from app.services.rag_service import rag_service
from app.services.repository_context_service import repository_context_service
from app.services.repository_service import repository_service

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/intelligence",
    tags=["Repository Intelligence"],
)


def _resolve_repo_for_user(
    db: Session,
    repository_id: int,
    user_id: int,
):
    repo = repository_service.get_repository_by_id(
        db=db,
        repository_id=repository_id,
        user_id=user_id,
    )
    if repo is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository {repository_id} not found.",
        )
    return repo


@router.post(
    "/context",
    response_model=RepositoryContext,
    status_code=status.HTTP_200_OK,
)
def generate_repository_context(
    request: RepositoryContextRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Build structured RepositoryContext from submitted files or a GitHub branch."""
    try:
        target_repo_id: int | None = None
        if request.files:
            raw_files = [f.model_dump() for f in request.files]
            ctx = repository_context_service.build_context_from_files(
                repository=request.repository,
                branch=request.branch,
                commit_sha=request.commit_sha,
                files=raw_files,
            )
            files_to_index = raw_files
            owned_repo = repository_service.get_repository_by_full_name(
                db=db,
                full_name=request.repository,
                user_id=current_user.id,
            )
            if owned_repo is not None:
                target_repo_id = owned_repo.id
        else:
            assert request.owner and request.repo_name
            with github_token_scope(gh_token):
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
            owned_repo = repository_service.get_repository_by_full_name(
                db=db,
                full_name=snapshot["full_name"],
                user_id=current_user.id,
            )
            if owned_repo is not None:
                target_repo_id = owned_repo.id

        if request.index_for_rag and files_to_index:
            if target_repo_id is None and request.repository != "local/repository":
                # Only index under an owned repository to preserve strict tenant isolation.
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Owned repository '{ctx.repository}' not found for RAG indexing.",
                )
            rag_service.index_files(
                repository_name=ctx.repository,
                branch=ctx.branch,
                commit_sha=ctx.commit_sha,
                files=files_to_index,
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
    try:
        repo = _resolve_repo_for_user(db, repository_id, current_user.id)
        if "/" not in repo.full_name:
            raise ValueError(f"Invalid repository full_name: {repo.full_name}")
        owner, repo_name = repo.full_name.split("/", 1)
        with github_token_scope(gh_token):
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
    """Run commit- and repository-isolated semantic code search for owned repositories."""
    try:
        if request.repository_id is not None:
            repo = _resolve_repo_for_user(db, request.repository_id, current_user.id)
        else:
            assert request.repository_name
            repo = repository_service.get_repository_by_full_name(
                db=db,
                full_name=request.repository_name,
                user_id=current_user.id,
            )
            if repo is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Repository '{request.repository_name}' not found.",
                )

        repo_name = repo.full_name
        raw_files = [f.model_dump() for f in request.files] if request.files else []
        if raw_files:
            if current_user.role not in ("admin", "developer"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Insufficient permissions to index repository files.",
                )
            rag_service.index_files(
                repository_name=repo_name,
                branch=request.branch,
                commit_sha=request.commit_sha,
                files=raw_files,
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
            )
        else:
            results = rag_service.search(
                repository_name=repo_name,
                commit_sha=request.commit_sha,
                query=request.query,
                top_k=request.top_k,
                db=db,
                repository_id=repo.id,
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
    _current_user: Annotated[User, Depends(require_developer)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Analyze cross-file bugs, security taints, conventions, and codebase recommendations."""
    try:
        if request.files:
            raw_files = [f.model_dump() for f in request.files]
            ctx = repository_context_service.build_context_from_files(
                repository=request.repository,
                branch=request.branch,
                commit_sha=request.commit_sha,
                files=raw_files,
            )
        else:
            assert request.owner and request.repo_name
            with github_token_scope(gh_token):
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
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception('detail="Cross-file review failed."')
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Cross-file review failed.",
        ) from exc
