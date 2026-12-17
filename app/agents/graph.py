from collections.abc import Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from app.agents.nodes.ai_reviewer import ai_review_node
from app.agents.nodes.bug_detector import bug_detector_node
from app.agents.nodes.code_analyzer import code_analyzer_node
from app.agents.nodes.coordinator import (
    coordinator_merge_node,
    coordinator_prepare_node,
)
from app.agents.nodes.report_generator import report_generator_node
from app.agents.nodes.security_analyzer import security_analyzer_node
from app.agents.nodes.specialized_agents import (
    architecture_agent_node,
    bug_detection_agent_node,
    performance_agent_node,
    security_agent_node,
)
from app.agents.nodes.test_executor import test_executor_node
from app.agents.nodes.test_generator import test_generator_node
from app.agents.state import CodeReviewState
from app.config import settings
from app.services.llm.manager import job_deadline_scope, llm_manager

NEXT_STAGE_AFTER_NODE: dict[str, str] = {
    "code_analysis": "Running security analysis",
    "security_analysis": "Running security analysis",
    "ai_review": "Generating tests",
    "coordinator_prepare": "Running multi-agent analysis",
    "coordinator_merge": "Generating tests",
    "test_generator": "Executing Docker tests",
    "test_execution": "Generating final report",
}


def should_run_sequential_agents(*, sequential_override: bool | None = None) -> bool:
    """Determine whether specialist agents execute sequentially or in controlled parallel."""
    if sequential_override is not None:
        return bool(sequential_override)
    mode = (settings.MULTI_AGENT_EXECUTION_MODE or "parallel").strip().lower()
    if mode == "sequential":
        return True
    if mode == "auto":
        if int(settings.LLM_MAX_CONCURRENT_REQUESTS) <= 1:
            return True
        try:
            spec = llm_manager.get_model_spec()
            if spec is not None and spec.effective_tpm_limit <= 12000:
                return True
        except Exception:  # noqa: BLE001
            return False
    return False


def _wire_specialist_edges(graph: StateGraph, *, sequential: bool) -> None:
    if sequential:
        graph.add_edge("coordinator_prepare", "security_agent")
        graph.add_edge("security_agent", "bug_agent")
        graph.add_edge("bug_agent", "performance_agent")
        graph.add_edge("performance_agent", "architecture_agent")
        graph.add_edge("architecture_agent", "coordinator_merge")
    else:
        graph.add_edge("coordinator_prepare", "security_agent")
        graph.add_edge("coordinator_prepare", "bug_agent")
        graph.add_edge("coordinator_prepare", "performance_agent")
        graph.add_edge("coordinator_prepare", "architecture_agent")
        graph.add_edge(
            ["security_agent", "bug_agent", "performance_agent", "architecture_agent"],
            "coordinator_merge",
        )


def _add_specialist_nodes(graph: StateGraph) -> None:
    graph.add_node("coordinator_prepare", coordinator_prepare_node)
    graph.add_node("security_agent", security_agent_node)
    graph.add_node("bug_agent", bug_detection_agent_node)
    graph.add_node("performance_agent", performance_agent_node)
    graph.add_node("architecture_agent", architecture_agent_node)
    graph.add_node("coordinator_merge", coordinator_merge_node)


def router_after_analysis(state: CodeReviewState):
    if not state.get("files"):
        return "report"
    if state.get("enable_multi_agent"):
        return "coordinator_prepare"
    return "ai_review"


def router_after_multi_analysis(state: CodeReviewState):
    if state.get("files"):
        return "coordinator_prepare"
    return "report"


def build_review_graph(*, sequential_agents: bool | None = None):
    """Compile the LangGraph code review workflow (single- or multi-agent capable)."""
    graph = StateGraph(CodeReviewState)

    graph.add_node("code_analysis", code_analyzer_node)
    graph.add_node("security_analysis", security_analyzer_node)
    graph.add_node("bug_detector", bug_detector_node)
    graph.add_node("ai_review", ai_review_node)

    _add_specialist_nodes(graph)

    graph.add_node("test_generator", test_generator_node)
    graph.add_node("test_execution", test_executor_node)
    graph.add_node("report", report_generator_node)

    graph.add_edge(START, "code_analysis")
    graph.add_edge("code_analysis", "security_analysis")
    graph.add_edge("security_analysis", "bug_detector")

    graph.add_conditional_edges(
        "bug_detector",
        router_after_analysis,
        {
            "ai_review": "ai_review",
            "coordinator_prepare": "coordinator_prepare",
            "report": "report",
        },
    )

    _wire_specialist_edges(
        graph,
        sequential=should_run_sequential_agents(sequential_override=sequential_override_from(sequential_agents)),
    )

    graph.add_edge("ai_review", "test_generator")
    graph.add_edge("coordinator_merge", "test_generator")
    graph.add_edge("test_generator", "test_execution")
    graph.add_edge("test_execution", "report")
    graph.add_edge("report", END)

    return graph.compile()


def sequential_override_from(val: bool | None) -> bool | None:
    return val


def build_multi_agent_review_graph(*, sequential_agents: bool | None = None):
    """Compile the dedicated Phase 13 multi-agent LangGraph workflow."""
    graph = StateGraph(CodeReviewState)

    graph.add_node("code_analysis", code_analyzer_node)
    graph.add_node("security_analysis", security_analyzer_node)
    graph.add_node("bug_detector", bug_detector_node)
    _add_specialist_nodes(graph)
    graph.add_node("test_generator", test_generator_node)
    graph.add_node("test_execution", test_executor_node)
    graph.add_node("report", report_generator_node)

    graph.add_edge(START, "code_analysis")
    graph.add_edge("code_analysis", "security_analysis")
    graph.add_edge("security_analysis", "bug_detector")

    graph.add_conditional_edges(
        "bug_detector",
        router_after_multi_analysis,
        {
            "coordinator_prepare": "coordinator_prepare",
            "report": "report",
        },
    )

    _wire_specialist_edges(
        graph,
        sequential=should_run_sequential_agents(sequential_override=sequential_agents),
    )

    graph.add_edge("coordinator_merge", "test_generator")
    graph.add_edge("test_generator", "test_execution")
    graph.add_edge("test_execution", "report")
    graph.add_edge("report", END)

    return graph.compile()


def run_review_workflow(
    initial_state: CodeReviewState,
    compiled_graph: Any = None,
    on_progress: Callable[[str], None] | None = None,
    run_config: RunnableConfig | None = None,
) -> dict[str, Any]:
    """Execute the review graph and optionally emit real stage transitions."""
    target_graph = compiled_graph or build_review_graph()
    deadline = initial_state.get("job_deadline_monotonic")

    with job_deadline_scope(deadline):
        if on_progress is None:
            return target_graph.invoke(initial_state, config=run_config)

        merged_state: dict[str, Any] = dict(initial_state)
        on_progress("Running static analysis")

        for update in target_graph.stream(
            initial_state, config=run_config, stream_mode="updates"
        ):
            for node_name, delta in update.items():
                if isinstance(delta, dict):
                    for key, val in delta.items():
                        if key == "errors" and isinstance(val, list):
                            merged_state["errors"] = list(
                                dict.fromkeys([*(merged_state.get("errors") or []), *val])
                            )
                        elif key == "skipped_files" and isinstance(val, list):
                            existing_sk = list(merged_state.get("skipped_files") or [])
                            seen_sk = {(s.get("file_path"), s.get("reason")) for s in existing_sk}
                            for sk in val:
                                sk_key = (sk.get("file_path"), sk.get("reason"))
                                if sk_key not in seen_sk:
                                    seen_sk.add(sk_key)
                                    existing_sk.append(sk)
                            merged_state["skipped_files"] = existing_sk
                        else:
                            merged_state[key] = val

                if node_name == "bug_detector":
                    if not merged_state.get("files"):
                        next_stage = "Generating final report"
                    elif merged_state.get("enable_multi_agent"):
                        next_stage = "Running multi-agent analysis"
                    else:
                        next_stage = "Running AI review"
                    on_progress(next_stage)
                elif node_name in NEXT_STAGE_AFTER_NODE:
                    on_progress(NEXT_STAGE_AFTER_NODE[node_name])

        return merged_state
