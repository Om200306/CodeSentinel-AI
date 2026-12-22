from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.agents.graph import build_review_graph, run_review_workflow
from app.agents.nodes.pr_comment_generator import pr_comment_generator_node
from app.agents.token_budget import filter_reviewable_files
from app.services.llm.token_tracker import track_llm_usage_scope

graph = build_review_graph()

SUPPORTED_LANGUAGES = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".java": "Java",
    ".go": "Go",
    ".php": "PHP",
    ".rs": "Rust",
    ".rb": "Ruby",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".hh": "C++",
    ".cs": "C#",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
}


class PRAnalysisService:
    """Service to analyze pull request changes through LangGraph and generate comments."""

    def analyze_pull_request(
        self,
        pr_data: dict,
        on_progress: Callable[[str], None] | None = None,
        *,
        enable_multi_agent: bool = False,
        organization_id: int | None = None,
        repository_id: int | None = None,
        user_id: int | None = None,
        db: Any = None,
        use_llm: bool = True,
        repository_full_name: str | None = None,
    ) -> dict:
        pr_files = pr_data.get("changed_files", [])

        source_files = []

        for file in pr_files:
            filename = file.get("filename", "")
            extension = Path(filename).suffix.lower()

            language = SUPPORTED_LANGUAGES.get(extension)
            content = file.get("content")

            if not language or not content:
                continue

            if file.get("status") == "removed":
                continue

            source_files.append({
                "file_path": filename,
                "language": language,
                "content": content,
            })

        reviewable_files, skipped_files = filter_reviewable_files(source_files)
        if not reviewable_files:
            return {
                "message": "No supported source files found.",
                "review_comments": [],
                "report": {},
            }

        initial_state: dict[str, Any] = {
            "files": reviewable_files,
            "skipped_files": skipped_files,
            "is_private": bool(pr_data.get("is_private", False)),
            "static_findings": [],
            "security_findings": [],
            "bug_findings": [],
            "quality_findings": [],
            "ai_review": {},
            "generated_tests": [],
            "errors": [],
        }
        run_config = None
        if enable_multi_agent:
            initial_state.update({
                "enable_multi_agent": True,
                "use_llm": use_llm,
                "repository": (
                    repository_full_name
                    or pr_data.get("full_name")
                    or f"{pr_data.get('owner', 'repo')}/{pr_data.get('repo_name', 'pr')}"
                ),
                "branch": pr_data.get("head_branch") or "main",
                "commit_sha": pr_data.get("head_sha") or "HEAD",
                "organization_id": organization_id,
                "repository_id": repository_id,
                "user_id": user_id,
                "focus_files": [f["file_path"] for f in source_files],
            })
            if db is not None:
                run_config = {"configurable": {"db": db}}

        with track_llm_usage_scope() as llm_acc:
            result = (
                run_review_workflow(
                    initial_state=initial_state,
                    compiled_graph=graph,
                    on_progress=on_progress,
                    run_config=run_config,
                )
                if run_config is not None
                else run_review_workflow(
                    initial_state=initial_state,
                    compiled_graph=graph,
                    on_progress=on_progress,
                )
            )

        report = result.get("report", {})
        llm_snapshot = llm_acc.snapshot()
        if llm_snapshot["calls"] > 0 and isinstance(report, dict):
            report["llm_telemetry"] = llm_snapshot

        comment_state = {
            "pr_files": pr_files,
            "report": report,
        }

        comment_result = pr_comment_generator_node(comment_state)

        return {
            "message": "PR analysis completed.",
            "review_comments": comment_result["review_comments"],
            "report": report,
        }


analysis_service = PRAnalysisService()
