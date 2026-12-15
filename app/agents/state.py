from typing import Any, TypedDict


class CodeReviewState(TypedDict, total=False):
    # Input
    files: list[dict[str, Any]]
    focus_files: list[str]
    repository: str
    branch: str
    commit_sha: str
    repository_id: int | None
    is_private: bool
    allowed_llm_providers: list[str]
    use_llm: bool
    enable_multi_agent: bool

    # Coverage & context diagnostics
    skipped_files: list[dict[str, str]]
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
    errors: list[str]

    # Final output
    report: dict[str, Any]
