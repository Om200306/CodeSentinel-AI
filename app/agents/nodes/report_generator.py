from app.agents.state import CodeReviewState
from app.config import settings


def report_generator_node(state: CodeReviewState) -> dict:
    files = state.get("files", [])
    static_findings = state.get("static_findings", [])
    ai_review = state.get("ai_review", {})
    errors = state.get("errors", [])

    generated_tests = state.get("generated_tests", [])
    security_findings = state.get("security_findings", [])
    bug_findings = state.get("bug_findings", [])
    quality_findings = state.get("quality_findings", [])

    ai_findings = ai_review.get("findings", [])
    all_findings = static_findings + ai_findings
    test_execution_results = state.get("test_execution_results", {})

    severity_counts = {
        "critical": 0,
        "high": 0,
        "medium": 0,
        "low": 0,
        "info": 0,
    }

    for finding in all_findings:
        severity = finding.get("severity", "info").lower()
        if severity in severity_counts:
            severity_counts[severity] += 1

    agent_execution = state.get("agent_execution") or {}
    failed_agents = int(agent_execution.get("failed_agents", 0) or 0)
    succeeded_agents = int(agent_execution.get("succeeded_agents", 0) or 0)
    agent_items = agent_execution.get("agents") or []
    failed_agent_names = [
        str(a.get("agent_name"))
        for a in agent_items
        if str(a.get("status") or "").lower() == "failed" and a.get("agent_name")
    ]
    skipped_agent_names = [
        str(a.get("agent_name"))
        for a in agent_items
        if str(a.get("status") or "").lower() == "skipped" and a.get("agent_name")
    ]
    required_agents = settings.required_specialist_agents_set
    required_agents_failed = [
        name for name in failed_agent_names if name in required_agents
    ]

    has_ai_failure = any(str(err).startswith("AI review failed") for err in errors)
    has_test_gen_failure = any(str(err).startswith("Test generation failed") for err in errors)

    rag_status = dict(state.get("rag_status") or {})
    rag_degraded = bool(
        rag_status.get("degraded")
        or rag_status.get("status") == "fallback_non_rag"
    )

    if not files:
        ai_review_status = "skipped"
        report_status = "completed"
    elif not ai_review or (failed_agents > 0 and succeeded_agents == 0):
        ai_review_status = "failed"
        report_status = "failed"
    elif has_ai_failure or failed_agents > 0 or required_agents_failed:
        ai_review_status = "partial"
        report_status = "partial"
    elif skipped_agent_names or has_test_gen_failure:
        ai_review_status = "completed"
        report_status = "partial"
    else:
        ai_review_status = "completed"
        report_status = "completed"

    # Build Phase 13 intelligent report extensions cleanly & backwards-compatibly
    ctx_dict = state.get("repository_context") or {}
    conventions = state.get("codebase_conventions") or {}
    repository_architecture = (
        {
            "repository": ctx_dict.get("repository"),
            "branch": ctx_dict.get("branch"),
            "commit_sha": ctx_dict.get("commit_sha"),
            "architectural_pattern": conventions.get("architectural_pattern"),
            "languages": ctx_dict.get("languages", {}),
            "frameworks": ctx_dict.get("frameworks", []),
            "key_directories": ctx_dict.get("key_directories", []),
            "entry_points": ctx_dict.get("entry_points", []),
            "summary": ctx_dict.get("architecture_summary", ""),
        }
        if ctx_dict
        else {}
    )

    cross_file_bugs = list(state.get("cross_file_findings") or [])
    security_detailed = [
        f for f in ai_findings if str(f.get("category", "")).lower() == "security"
    ]
    performance_findings = [
        f for f in ai_findings if str(f.get("category", "")).lower() == "performance"
    ]
    architecture_recommendations = [
        f
        for f in ai_findings
        if f.get("agent_name") == "ArchitectureAgent"
        or f.get("source") == "architecture_agent"
    ]

    mem_raw = state.get("memory_summary") or {}
    recurring_issues = [
        f for f in ai_findings if f.get("is_recurring")
    ] or list(mem_raw.get("recurring_issues") or [])

    skipped_files = list(state.get("skipped_files") or [])
    skipped_paths = {s.get("file_path") for s in skipped_files if s.get("file_path")}
    coverage = {
        "total_input_files": len(files),
        "reviewed_files": max(0, len(files) - len(skipped_paths)),
        "skipped_files_count": len(skipped_files),
        "rag_degraded": rag_degraded,
        "required_agents_failed": required_agents_failed,
        "skipped_agents": skipped_agent_names,
        "incomplete_coverage": bool(
            skipped_files
            or has_ai_failure
            or failed_agents > 0
            or skipped_agent_names
            or rag_degraded
        ),
    }

    report = {
        # Preserved Phases 4-12 core keys
        "status": report_status,
        "ai_review_status": ai_review_status,
        "total_files": len(files),
        "total_findings": len(all_findings),
        "severity_counts": severity_counts,
        "security_issues": len(security_findings),
        "static_bug_issues": len(bug_findings),
        "quality_issues": len(quality_findings),
        "ai_findings": ai_findings,
        "static_findings": static_findings,
        "summary": ai_review.get("summary", "AI review unavailable"),
        "overall_risk": ai_review.get("overall_risk", "unknown"),
        "optimization_suggestions": ai_review.get("optimization_suggestions", []),
        "generated_tests": generated_tests,
        "test_execution_results": test_execution_results,
        "errors": errors,
        # Phase 13 Intelligent Report additions
        "repository_architecture": repository_architecture,
        "repository_observations": list(agent_execution.get("observations") or []),
        "cross_file_bugs": cross_file_bugs,
        "security_findings_detailed": security_detailed,
        "performance_findings": performance_findings,
        "architecture_recommendations": architecture_recommendations,
        "codebase_suggestions": list(state.get("codebase_suggestions") or []),
        "recurring_issues": recurring_issues,
        "agent_execution": agent_execution,
        "remediation_order": list(state.get("remediation_order") or []),
        "skipped_files": skipped_files,
        "coverage": coverage,
        "rag_status": rag_status,
        "llm_telemetry": dict(state.get("llm_telemetry") or {}),
    }

    return {"report": report}
