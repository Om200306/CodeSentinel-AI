from typing import Any

from langchain_core.tools import BaseTool, tool
from sqlalchemy.orm import Session

from app.schemas.repository_context import RepositoryContext
from app.services.agent_tool_service import RepositoryToolToolkit


@tool
def get_file_findings(
    file_path: str,
    findings: list[dict],
) -> list[dict]:
    """Retrieve static analysis findings for a file."""
    return [
        finding for finding in findings
        if finding.get("file_path") == file_path
    ]


def build_repository_tools(
    *,
    ctx: RepositoryContext,
    files: list[dict[str, Any]],
    previous_findings: list[dict[str, Any]] | None = None,
    db: Session | None = None,
    organization_id: int | None = None,
    repository_id: int | None = None,
    user_id: int | None = None,
    max_tool_calls: int = 20,
    max_output_chars: int = 6000,
    max_read_lines: int = 200,
    timeout_seconds: float = 5.0,
) -> tuple[RepositoryToolToolkit, list[BaseTool]]:
    """Build a scoped, read-only RepositoryToolToolkit and matching LangChain tools."""
    toolkit = RepositoryToolToolkit(
        ctx=ctx,
        files=files,
        previous_findings=previous_findings,
        db=db,
        organization_id=organization_id,
        repository_id=repository_id,
        user_id=user_id,
        max_tool_calls=max_tool_calls,
        max_output_chars=max_output_chars,
        max_read_lines=max_read_lines,
        timeout_seconds=timeout_seconds,
    )
    return toolkit, toolkit.as_langchain_tools()
