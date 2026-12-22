import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.agents.graph import build_multi_agent_review_graph, build_review_graph
from app.api.dependencies import authorize_repository_target, get_current_user
from app.database.session import get_db
from app.models import User
from app.schemas.agent import AgentReviewRequest
from app.schemas.analysis import CodeAnalysisRequest
from app.schemas.intelligence import MultiAgentReviewRequest
from app.services.authorization_service import PERM_REVIEW_RUN
from app.services.code_analysis_service import code_analyzer

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/review",
    tags=["Code Review"],
)


def _require_ad_hoc_review_permission(current_user: User) -> None:
    if current_user.role not in ("admin", "developer"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions for this operation.",
        )


@router.post("/analyze")
def code_analyze(
    request: CodeAnalysisRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Run static code analysis on a single source file."""
    if request.repository_id is not None:
        authorize_repository_target(
            db,
            current_user=current_user,
            repository_id=request.repository_id,
            permission=PERM_REVIEW_RUN,
            require_active_repo=True,
            require_found=True,
            legacy_missing_as_permission_error=True,
        )
    else:
        _require_ad_hoc_review_permission(current_user)

    try:
        result = code_analyzer.analyze_code(
            code=request.code,
            file_path=request.file_path,
            language=request.language,
        )
        return result
    except ValueError as e:
        raise HTTPException(
            status_code=400,
            detail=str(e),
        ) from e
    except RuntimeError as e:
        raise HTTPException(
            status_code=500,
            detail=str(e),
        ) from e


@router.post("/agent")
def run_code_review(
    request: AgentReviewRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    if request.repository_id is not None:
        authorize_repository_target(
            db,
            current_user=current_user,
            repository_id=request.repository_id,
            permission=PERM_REVIEW_RUN,
            require_active_repo=True,
            require_found=True,
            legacy_missing_as_permission_error=True,
        )
    else:
        _require_ad_hoc_review_permission(current_user)

    try:
        graph = build_review_graph()

        initial_state = {
            "files": [
                file.model_dump()
                for file in request.files
            ],
            "static_findings": [],
            "security_findings": [],
            "bug_findings": [],
            "quality_findings": [],
            "ai_review": {},
            "generated_tests": [],
            "errors": [],
        }

        result = graph.invoke(initial_state)

        return result["report"]

    except Exception as error:
        logger.exception("Agent review execution failed")
        raise HTTPException(
            status_code=500,
            detail="Agent execution failed.",
        ) from error


@router.post("/multi-agent")
def run_multi_agent_code_review(
    request: MultiAgentReviewRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Execute the multi-agent LangGraph code review workflow under repository RBAC."""
    repo_name = request.repository
    organization_id: int | None = None
    repository_id = request.repository_id

    if repository_id is not None:
        repo, _ = authorize_repository_target(
            db,
            current_user=current_user,
            repository_id=repository_id,
            permission=PERM_REVIEW_RUN,
            require_active_repo=True,
            require_found=True,
            legacy_missing_as_permission_error=True,
        )
        if repo is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Repository not found.")
        repo_name = repo.full_name
        organization_id = repo.organization_id
    elif request.repository and request.repository != "local/repository":
        repo, _ = authorize_repository_target(
            db,
            current_user=current_user,
            full_name=request.repository,
            permission=PERM_REVIEW_RUN,
            require_active_repo=True,
            legacy_missing_as_permission_error=True,
        )
        if repo is not None:
            repo_name = repo.full_name
            organization_id = repo.organization_id
            repository_id = repo.id
        else:
            _require_ad_hoc_review_permission(current_user)
    else:
        _require_ad_hoc_review_permission(current_user)

    try:
        graph = build_multi_agent_review_graph()
        initial_state = {
            "files": [file.model_dump() for file in request.files],
            "focus_files": list(request.focus_files or []),
            "repository": repo_name,
            "branch": request.branch,
            "commit_sha": request.commit_sha,
            "organization_id": organization_id,
            "repository_id": repository_id,
            "enable_multi_agent": True,
            "use_llm": request.use_llm,
            "static_findings": [],
            "security_findings": [],
            "bug_findings": [],
            "quality_findings": [],
            "ai_review": {},
            "generated_tests": [],
            "errors": [],
        }
        result = graph.invoke(
            initial_state,
            config={"configurable": {"db": db}},
        )
        return result["report"]
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Multi-agent review execution failed")
        raise HTTPException(
            status_code=500,
            detail="Multi-agent review execution failed.",
        ) from error
