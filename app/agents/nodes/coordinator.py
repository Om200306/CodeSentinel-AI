import logging
import re
import time
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.agents.state import CodeReviewState
from app.agents.token_budget import (
    build_token_batches,
    deduplicate_ai_findings,
    deduplicate_optimizations,
    deduplicate_rag_chunks,
    filter_reviewable_files,
    get_effective_input_budget,
    merge_overall_risk,
    prioritize_files_for_review,
)
from app.config import settings
from app.models import Repository
from app.schemas.multi_agent import AgentTelemetryItem, RemediationStep
from app.schemas.repository_context import RepositoryContext
from app.schemas.review_memory import MemoryRevalidationSummary
from app.services.cross_file_analyzer import cross_file_analyzer
from app.services.llm.exceptions import is_fatal_cancellation_error
from app.services.llm.manager import llm_manager
from app.services.rag_service import rag_service
from app.services.repository_context_service import repository_context_service
from app.services.review_memory_service import review_memory_service

logger = logging.getLogger(__name__)

_SEVERITY_WEIGHT = {
    "critical": 5,
    "high": 4,
    "medium": 3,
    "low": 2,
    "info": 1,
}

_CATEGORY_WEIGHT = {
    "security": 4,
    "bug": 3,
    "performance": 2,
    "quality": 1,
}


def coordinator_prepare_node(
    state: CodeReviewState,
    config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """Build repository context, retrieve RAG context, run cross-file AST, and load memory."""
    raw_files = list(state.get("files") or [])
    existing_skipped = list(state.get("skipped_files") or [])
    files, newly_skipped = filter_reviewable_files(raw_files)
    seen_sk = {(s.get("file_path"), s.get("reason")) for s in existing_skipped}
    for sk in newly_skipped:
        if (sk.get("file_path"), sk.get("reason")) not in seen_sk:
            existing_skipped.append(sk)
            seen_sk.add((sk.get("file_path"), sk.get("reason")))
    focus_files = list(state.get("focus_files") or []) or [
        f.get("file_path") for f in files if f.get("file_path")
    ]
    repo_name = state.get("repository") or "local/repository"
    branch = state.get("branch") or "main"
    commit_sha = state.get("commit_sha") or "HEAD"

    existing_ctx_raw = state.get("repository_context")
    if existing_ctx_raw:
        ctx = RepositoryContext.model_validate(existing_ctx_raw)
    else:
        ctx = repository_context_service.build_context_from_files(
            repository=repo_name,
            branch=branch,
            commit_sha=commit_sha,
            files=files,
        )

    configurable = (config or {}).get("configurable", {})
    db = configurable.get("db")

    # Retrieve semantic + dependency-linked chunks when commit was indexed (never fail review if empty)
    retrieved_chunks = deduplicate_rag_chunks(list(state.get("retrieved_chunks") or []), max_items=8)
    rag_status: dict[str, Any] = dict(state.get("rag_status") or {})
    if rag_status.get("status") == "fallback_non_rag" or not settings.RAG_ENABLED:
        if not settings.RAG_ENABLED and not rag_status:
            rag_status = {"status": "disabled", "retrieved_chunks": 0}
    elif not retrieved_chunks and files:
        try:
            hits = rag_service.retrieve_related_context(
                ctx=ctx,
                focus_files=focus_files[:8],
                query="security bug authentication validation query database",
                top_k=8,
                db=db,
                repository_id=state.get("repository_id"),
                organization_id=state.get("organization_id"),
            )
            retrieved_chunks = deduplicate_rag_chunks([h.model_dump() for h in hits], max_items=8)
            rag_status = {
                "status": "ok" if retrieved_chunks else "empty_non_rag",
                "retrieved_chunks": len(retrieved_chunks),
            }
        except Exception as exc:
            if is_fatal_cancellation_error(exc):
                raise
            logger.warning("RAG retrieval skipped during coordinator_prepare: %s", exc)
            rag_status = {
                "status": "fallback_non_rag",
                "degraded": True,
                "reason": str(exc)[:200],
                "retrieved_chunks": 0,
            }

    # Cross-file AST defect analysis + codebase conventions/recommendations
    cross_result = cross_file_analyzer.analyze_repository(
        ctx=ctx,
        files=files,
        focus_files=focus_files if state.get("focus_files") else None,
    )
    cross_file_dicts = [f.to_finding_dict() for f in cross_result.cross_file_findings]

    # Retrieve & revalidate historical memory against the current commit
    memory_summary_dict = state.get("memory_summary")
    if memory_summary_dict is None and state.get("repository_id") is not None and db is not None:
        try:
            state_org_id = state.get("organization_id")
            if state_org_id is not None:
                repo_obj = db.get(Repository, int(state["repository_id"]))
                if repo_obj is None or repo_obj.organization_id != state_org_id:
                    raise PermissionError("Repository organization mismatch for review memory access.")
            mem_summary = review_memory_service.retrieve_and_revalidate(
                db=db,
                repository_id=int(state["repository_id"]),
                current_files=files,
                current_findings=(state.get("static_findings") or []) + cross_file_dicts,
                focus_files=focus_files,
                query=" ".join(focus_files[:5]),
            )
            memory_summary_dict = mem_summary.model_dump(mode="json")
        except Exception as exc:
            if is_fatal_cancellation_error(exc):
                raise
            logger.warning("Review memory retrieval skipped: %s", exc)

    prepared_batches: list[list[dict[str, Any]]] = []
    if files and state.get("use_llm", False):
        try:
            spec = llm_manager.get_model_spec()
            cfg_in = int(settings.LLM_MAX_INPUT_TOKENS or 0)
            cfg_out = int(settings.LLM_OUTPUT_TOKEN_RESERVE or 0)
            m_in = (
                min(spec.max_input_tokens, cfg_in)
                if (spec and cfg_in > 0)
                else (spec.max_input_tokens if spec else (cfg_in if cfg_in > 0 else None))
            )
            m_out = (
                min(spec.max_output_tokens, cfg_out)
                if (spec and cfg_out > 0)
                else (spec.max_output_tokens if spec else (cfg_out if cfg_out > 0 else None))
            )
            budget = get_effective_input_budget(
                reserved_prompt_tokens=900,
                model_max_input=m_in,
                model_tpm_limit=spec.effective_tpm_limit if spec else None,
                model_output_reserve=m_out,
            )
            ordered = prioritize_files_for_review(
                files,
                focus_files=state.get("focus_files"),
                static_findings=(state.get("static_findings") or []) + cross_file_dicts,
            )
            prepared_batches = build_token_batches(ordered[:8], max_batch_tokens=budget)[:2]
        except Exception:  # noqa: BLE001
            prepared_batches = []

    return {
        "repository_context": ctx.model_dump(),
        "retrieved_chunks": retrieved_chunks,
        "cross_file_findings": cross_file_dicts,
        "codebase_conventions": cross_result.conventions.model_dump(),
        "codebase_suggestions": [
            r.model_dump() for r in cross_result.codebase_recommendations
        ],
        "memory_summary": memory_summary_dict or {},
        "rag_status": rag_status,
        "skipped_files": existing_skipped,
        "prepared_specialist_batches": prepared_batches,
    }


_JS_NUMBER_COERCE_RE = re.compile(r"\b(Number|parseFloat|parseInt)\s*\([^)]*\)", re.IGNORECASE)


def _is_known_semantic_false_positive(finding: dict[str, Any]) -> bool:
    """Detect deterministic language-semantic hallucinations (e.g., JS Number(x).toFixed() TypeError)."""
    file_path = str(finding.get("file_path") or "").lower()
    if not file_path.endswith((".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")):
        return False
    combined = " ".join(
        str(finding.get(k) or "")
        for k in ("title", "description", "evidence")
    )
    lowered = combined.lower()
    return bool(
        "typeerror" in lowered
        and _JS_NUMBER_COERCE_RE.search(combined)
        and any(m in lowered for m in (".tofixed", ".toprecision", ".toexponential", ".tostring"))
    )


def verify_ai_findings(
    findings: list[dict[str, Any]],
    files: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Filter deterministic false positives and ground line numbers & evidence against source files."""
    if not findings:
        return []
    files_by_path = {
        str(f.get("file_path") or ""): str(f.get("content") or "")
        for f in (files or [])
        if f.get("file_path")
    }
    verified: list[dict[str, Any]] = []
    for raw in findings:
        item = dict(raw)
        fpath = str(item.get("file_path") or "")
        if files_by_path and fpath not in files_by_path:
            continue
        if _is_known_semantic_false_positive(item):
            continue

        content = files_by_path.get(fpath)
        if isinstance(content, str) and content:
            lines = content.splitlines()
            line_no = item.get("line")
            if isinstance(line_no, int) and (line_no < 1 or line_no > max(1, len(lines))):
                item["line"] = None

            evidence = str(item.get("evidence") or "").strip()
            if len(evidence) >= 8:
                ev_tokens = [
                    tok.strip()
                    for tok in evidence.splitlines()
                    if len(tok.strip()) >= 6
                ] or [evidence]
                if not any(tok in content for tok in ev_tokens):
                    conf = float(item.get("confidence") or 0.5)
                    item["confidence"] = round(min(conf, 0.45), 2)
        verified.append(item)
    return verified


def _resolve_finding_conflicts(
    raw_findings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate findings across agents and resolve overlapping (file_path, line) conflicts."""
    deduped_initial = deduplicate_ai_findings(raw_findings)
    grouped: dict[tuple[str, int | None], list[dict[str, Any]]] = {}

    for item in deduped_initial:
        key = (str(item.get("file_path") or ""), item.get("line"))
        grouped.setdefault(key, []).append(item)

    resolved: list[dict[str, Any]] = []
    conflicts_resolved = 0

    for (_path, line), items in grouped.items():
        if line is None or len(items) == 1:
            resolved.extend(items)
            continue

        # On identical (file_path, line), keep one finding per distinct title/category theme
        # or resolve conflicts when different agents flag the exact same issue differently.
        ranked = sorted(
            items,
            key=lambda f: (
                _SEVERITY_WEIGHT.get(str(f.get("severity", "info")).lower(), 0),
                _CATEGORY_WEIGHT.get(str(f.get("category", "quality")).lower(), 0),
                float(f.get("confidence", 0.5) or 0.5),
            ),
            reverse=True,
        )

        kept: list[dict[str, Any]] = []
        for candidate in ranked:
            cand_words = {
                w
                for w in str(candidate.get("title") or "").lower().split()
                if len(w) >= 3
            }
            duplicate_existing = None
            for prev in kept:
                prev_words = {
                    w
                    for w in str(prev.get("title") or "").lower().split()
                    if len(w) >= 3
                }
                overlap = (
                    len(cand_words & prev_words) / len(cand_words | prev_words)
                    if (cand_words and prev_words)
                    else 0.0
                )
                same_cat = candidate.get("category") == prev.get("category")
                if overlap >= 0.45 or (
                    same_cat and candidate.get("agent_name") != prev.get("agent_name") and overlap >= 0.25
                ):
                    duplicate_existing = prev
                    break

            if duplicate_existing is not None:
                conflicts_resolved += 1
                note = str(candidate.get("recommendation") or "").strip()
                if note and note not in str(duplicate_existing.get("recommendation") or ""):
                    duplicate_existing["recommendation"] = (
                        f"{duplicate_existing['recommendation']} ({candidate.get('agent_name', 'agent')}: {note})"
                    )
            else:
                kept.append(candidate)

        resolved.extend(kept)

    return resolved, conflicts_resolved


def coordinator_merge_node(state: CodeReviewState) -> dict[str, Any]:
    """Combine specialist agent outputs, resolve conflicts, apply memory, and rank remediation."""
    started = time.monotonic()
    agent_keys = [
        "security_agent_result",
        "bug_agent_result",
        "performance_agent_result",
        "architecture_agent_result",
    ]

    raw_findings: list[dict[str, Any]] = []
    raw_optimizations: list[dict[str, Any]] = []
    observations: list[str] = []
    errors = list(state.get("errors") or [])
    telemetry: list[dict[str, Any]] = []

    token_totals = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
    total_agent_duration = 0.0
    succeeded_agents = 0
    failed_agents = 0

    for key in agent_keys:
        res = state.get(key)
        if not res:
            continue
        agent_name = str(res.get("agent_name") or key)
        status = str(res.get("status") or "completed")
        duration = float(res.get("duration_ms") or 0.0)
        usage = res.get("token_usage") or {}
        total_agent_duration += duration

        for tkey in ("prompt_tokens", "completion_tokens", "total_tokens"):
            token_totals[tkey] += int(usage.get(tkey, 0) or 0)

        if status == "failed":
            failed_agents += 1
            err_msg = str(res.get("error") or f"{agent_name} failed")
            errors.append(err_msg)
        else:
            succeeded_agents += 1
            raw_findings.extend(res.get("findings") or [])
            raw_optimizations.extend(res.get("optimization_suggestions") or [])
            observations.extend(res.get("observations") or [])

        telemetry.append(
            AgentTelemetryItem(
                agent_name=agent_name,
                status=status,
                duration_ms=duration,
                finding_count=len(res.get("findings") or []),
                token_usage=usage,
                error=res.get("error"),
                provider=res.get("provider"),
                model=res.get("model"),
                fallback_used=bool(res.get("fallback_used", False)),
                fallback_attempts=int(res.get("fallback_attempts", 0) or 0),
                retry_count=int(res.get("retry_count", 0) or 0),
                repair_attempts=int(res.get("repair_attempts", 0) or 0),
                structured_output_failures=int(res.get("structured_output_failures", 0) or 0),
                queue_wait_seconds=float(res.get("queue_wait_seconds", 0.0) or 0.0),
                rate_limit_wait_seconds=float(res.get("rate_limit_wait_seconds", 0.0) or 0.0),
            ).model_dump()
        )

    verified_findings = verify_ai_findings(raw_findings, state.get("files"))
    resolved_findings, conflicts_resolved = _resolve_finding_conflicts(verified_findings)

    # Apply ReviewMemory filtering (suppress dismissed) & recurrence tagging
    mem_raw = state.get("memory_summary") or {}
    if mem_raw and mem_raw.get("repository_id") is not None:
        mem_summary = MemoryRevalidationSummary.model_validate(mem_raw)
        final_findings = review_memory_service.apply_memory_to_findings(
            resolved_findings, mem_summary
        )
    else:
        final_findings = resolved_findings

    deduped_opts = deduplicate_optimizations(raw_optimizations)

    # Compute overall risk from highest verified severity across static + coordinated findings
    all_for_risk = (state.get("static_findings") or []) + final_findings
    sev_to_risk = []
    for item in all_for_risk:
        sev = str(item.get("severity") or "low").lower()
        sev_to_risk.append("low" if sev == "info" else sev)
    overall_risk = merge_overall_risk(sev_to_risk) if sev_to_risk else "low"

    # Build prioritized remediation order
    ranked_for_remediation = sorted(
        final_findings,
        key=lambda f: (
            _SEVERITY_WEIGHT.get(str(f.get("severity", "info")).lower(), 0),
            1 if f.get("is_recurring") else 0,
            1 if f.get("finding_type") else 0,
            _CATEGORY_WEIGHT.get(str(f.get("category", "quality")).lower(), 0),
        ),
        reverse=True,
    )
    remediation_order = [
        RemediationStep(
            priority=idx + 1,
            severity=str(f.get("severity") or "medium"),
            category=str(f.get("category") or "quality"),
            title=str(f.get("title") or "Issue"),
            file_path=str(f.get("file_path") or ""),
            line=f.get("line"),
            rationale=str(f.get("recommendation") or f.get("description") or ""),
        ).model_dump()
        for idx, f in enumerate(ranked_for_remediation[:20])
    ]

    ctx_dict = state.get("repository_context") or {}
    arch_summary = str(ctx_dict.get("architecture_summary") or "")
    cross_count = len(state.get("cross_file_findings") or [])
    summary_parts = [
        f"Multi-agent review completed ({succeeded_agents}/{succeeded_agents + failed_agents} specialist agents succeeded).",
        f"Identified {len(final_findings)} coordinated finding(s) including {cross_count} cross-file insight(s).",
    ]
    if arch_summary:
        summary_parts.append(arch_summary)
    if failed_agents:
        summary_parts.append(
            f"{failed_agents} agent(s) encountered errors; findings from remaining agents were preserved."
        )

    coord_duration = round((time.monotonic() - started) * 1000, 2)
    agent_execution = {
        "agents": telemetry,
        "succeeded_agents": succeeded_agents,
        "failed_agents": failed_agents,
        "conflicts_resolved": conflicts_resolved,
        "total_duration_ms": round(total_agent_duration + coord_duration, 2),
        "token_usage": token_totals,
        "observations": list(dict.fromkeys(observations)),
    }

    ai_review = {
        "summary": " ".join(summary_parts),
        "findings": final_findings,
        "optimization_suggestions": deduped_opts,
        "overall_risk": overall_risk,
    }

    skipped_files = list(state.get("skipped_files") or [])
    seen_skipped = {(s.get("file_path"), s.get("reason")) for s in skipped_files}
    for key in agent_keys:
        res = state.get(key) or {}
        for sk in res.get("skipped_files") or []:
            pair = (sk.get("file_path"), sk.get("reason"))
            if pair not in seen_skipped:
                seen_skipped.add(pair)
                skipped_files.append(sk)

    out_dict: dict[str, Any] = {
        "ai_review": ai_review,
        "errors": errors,
        "agent_execution": agent_execution,
        "remediation_order": remediation_order,
    }
    if skipped_files:
        out_dict["skipped_files"] = skipped_files
    return out_dict
