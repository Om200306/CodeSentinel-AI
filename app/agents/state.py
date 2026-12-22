from typing import Annotated, Any, TypedDict


def _merge_unique_str_list(
    existing: list[str] | None,
    update: list[str] | None,
) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for item in [*(existing or []), *(update or [])]:
        if item not in seen:
            seen.add(item)
            merged.append(item)
    return merged


def _merge_skipped_files(
    existing: list[dict[str, str]] | None,
    update: list[dict[str, str]] | None,
) -> list[dict[str, str]]:
    merged: list[dict[str, str]] = []
    seen: set[tuple[str | None, str | None]] = set()
    for item in [*(existing or []), *(update or [])]:
        key = (item.get("file_path"), item.get("reason"))
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


class CodeReviewState(TypedDict, total=False):
    # Input
    files: list[dict[str, Any]]
    focus_files: list[str]
    repository: str
    branch: str
    commit_sha: str
    organization_id: int | None
    repository_id: int | None
    user_id: int | None
    is_private: bool
    allowed_llm_providers: list[str]
    use_llm: bool
    enable_multi_agent: bool
    generate_tests: bool
    job_deadline_monotonic: float | None

    # Coverage & context diagnostics
    skipped_files: Annotated[list[dict[str, str]], _merge_skipped_files]
    rag_status: dict[str, Any]
    llm_telemetry: dict[str, Any]

    # Static analysis
    static_findings: list[dict[str, Any]]

    # Categorized findings
    security_findings: list[dict[str, Any]]
    bug_findings: list[dict[str, Any]]
    quality_findings: list[dict[str, Any]]

    # Phase 13 Context, Cross-File, Memory, and Multi-Agent state
    repository_context: dict[str, Any]
    retrieved_chunks: list[dict[str, Any]]
    cross_file_findings: list[dict[str, Any]]
    codebase_conventions: dict[str, Any]
    codebase_suggestions: list[dict[str, Any]]
    memory_summary: dict[str, Any]
    prepared_specialist_batches: list[list[dict[str, Any]]]

    security_agent_result: dict[str, Any]
    bug_agent_result: dict[str, Any]
    performance_agent_result: dict[str, Any]
    architecture_agent_result: dict[str, Any]

    agent_execution: dict[str, Any]
    remediation_order: list[dict[str, Any]]

    # AI analysis
    ai_review: dict[str, Any]

    # Generated tests
    generated_tests: list[dict[str, Any]]

    # Test execution results
    test_execution_results: dict[str, Any]

    # Errors
    errors: Annotated[list[str], _merge_unique_str_list]

    # Final output
    report: dict[str, Any]
