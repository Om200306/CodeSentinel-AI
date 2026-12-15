import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.agents.graph import build_multi_agent_review_graph, build_review_graph
from app.api.dependencies import require_developer
from app.database.session import get_db
from app.models import Repository, User
from app.schemas.agent import AgentReviewRequest
from app.schemas.analysis import CodeAnalysisRequest
from app.schemas.intelligence import MultiAgentReviewRequest
from app.services.code_analysis_service import code_analyzer
from app.services.repository_service import repository_service

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/review",
    tags=["Code Review"],
)


@router.post("/analyze")
def code_analyze(
    request: CodeAnalysisRequest,
    _current_user: Annotated[User, Depends(require_developer)],
):
    """Run static code analysis on a single source file."""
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
    _current_user: Annotated[User, Depends(require_developer)],
):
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
    current_user: Annotated[User, Depends(require_developer)],
):
    """Execute the Phase 13 multi-agent LangGraph code review workflow."""
    repo_name = request.repository
    if request.repository_id is not None:
        owned_repo = repository_service.get_repository_by_id(
            db=db,
            repository_id=request.repository_id,
            user_id=current_user.id,
        )
        if owned_repo is None:
            exists = db.get(Repository, request.repository_id) is not None
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN
                if exists
                else status.HTTP_404_NOT_FOUND,
                detail=(
                    "Not authorized to access this repository."
                    if exists
                    else f"Repository {request.repository_id} not found."
                ),
            )
        repo_name = owned_repo.full_name

    try:
        graph = build_multi_agent_review_graph()
        initial_state = {
            "files": [file.model_dump() for file in request.files],
            "focus_files": list(request.focus_files or []),
            "repository": repo_name,
            "branch": request.branch,
            "commit_sha": request.commit_sha,
            "repository_id": request.repository_id,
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
