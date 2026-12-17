import logging

from app.agents.state import CodeReviewState
from app.agents.token_budget import filter_reviewable_files
from app.services.analyzers.eslint_config import eslint_repo_context
from app.services.analyzers.subprocess_utils import AnalyzerExecutionError
from app.services.code_analysis_service import code_analyzer
from app.services.llm.exceptions import is_fatal_cancellation_error

logger = logging.getLogger(__name__)


def code_analyzer_node(state: CodeReviewState) -> dict:
    """Run static analyzers on each file without letting one failure abort others."""
    all_findings = []
    errors = list(state.get("errors", []))
    seen_shared_errors: set[str] = set()

    raw_files = state.get("files", [])
    existing_skipped = list(state.get("skipped_files") or [])
    files, newly_skipped = filter_reviewable_files(raw_files)
    seen_sk = {(s.get("file_path"), s.get("reason")) for s in existing_skipped}
    for sk in newly_skipped:
        if (sk.get("file_path"), sk.get("reason")) not in seen_sk:
            existing_skipped.append(sk)
            seen_sk.add((sk.get("file_path"), sk.get("reason")))

    with eslint_repo_context(files):
        for file in files:
            file_path = file.get("file_path", "UNKNOWN")
            try:
                result = code_analyzer.analyze_code(
                    code=file.get("content"),
                    language=file.get("language"),
                    file_path=file_path,
                )

                all_findings.extend(result.get("findings", []))

            except Exception as error:
                if is_fatal_cancellation_error(error):
                    raise
                if isinstance(error, AnalyzerExecutionError) and error.error_kind in {
                    "missing_tool",
                    "config_error",
                }:
                    dedup_key = (
                        f"{error.error_kind}:{error.tool}:{error.config_key or 'default'}"
                    )
                    if dedup_key in seen_shared_errors:
                        continue
                    seen_shared_errors.add(dedup_key)

                logger.warning(
                    "Static analysis failed for %s: %s",
                    file_path,
                    error,
                )
                errors.append(f"{file_path} : {error!s}")

    out: dict = {
        "static_findings": all_findings,
        "errors": errors,
    }
    if existing_skipped:
        out["skipped_files"] = existing_skipped
    return out
