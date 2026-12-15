from app.agents import graph as graph_module
from app.agents.nodes import specialized_agents
from app.agents.nodes.coordinator import _resolve_finding_conflicts
from app.schemas.multi_agent import (
    SpecializedLLMAgentResponse,
    SpecializedLLMFinding,
    SpecializedLLMOptimization,
)
from app.services.review_memory_service import compute_finding_fingerprint


def _sample_repo_files():
    return [
        {
            "file_path": "app/config.py",
            "language": "Python",
            "content": (
                "from pydantic_settings import BaseSettings\n\n"
                "class Settings(BaseSettings):\n"
                "    DATABASE_URL: str\n"
            ),
        },
        {
            "file_path": "app/services/user_service.py",
            "language": "Python",
            "content": (
                "from typing import Optional\n\n"
                "class UserService:\n"
                "    def find_user(self, cursor, username: str) -> dict:\n"
                "        cursor.execute(f'SELECT * FROM users WHERE name={username}')\n"
                "        return {'id': 1, 'name': username}\n\n"
                "def get_profile(user_id: int) -> Optional[dict]:\n"
                "    if user_id <= 0:\n"
                "        return None\n"
                "    return {'email': 'a@b.com'}\n\n"
                "def hash_identifier(value: str) -> str:\n"
                "    return value.strip().lower()\n\n"
                "user_service = UserService()\n"
            ),
        },
        {
            "file_path": "app/routes/users.py",
            "language": "Python",
            "content": (
                "import time\n"
                "import yaml\n"
                "from app.services.user_service import get_profile, hash_identifier, user_service\n\n"
                "def hash_identifier(value: str) -> str:\n"
                "    return value.lower()\n\n"
                "async def load_users(db, cursor, username: str, ids: list[int], raw_yaml: str):\n"
                "    time.sleep(0.1)\n"
                "    cfg = yaml.load(raw_yaml)\n"
                "    row = user_service.find_user(cursor, username)\n"
                "    prof = get_profile(1, extra_kw=True)\n"
                "    mail = prof.email\n"
                "    results = []\n"
                "    for uid in ids:\n"
                "        results.append(db.query(object).filter(uid == uid).first())\n"
                "    return row, mail, results, cfg\n"
            ),
        },
    ]


def _stub_non_phase13_nodes(monkeypatch):
    monkeypatch.setattr(
        graph_module,
        "code_analyzer_node",
        lambda state: {"static_findings": []},
    )
    monkeypatch.setattr(
        graph_module,
        "test_generator_node",
        lambda state: {"generated_tests": []},
    )
    monkeypatch.setattr(
        graph_module,
        "test_executor_node",
        lambda state: {"test_execution_results": {"status": "skipped"}},
    )


def test_multi_agent_langgraph_collaboration_and_intelligent_report(monkeypatch):
    _stub_non_phase13_nodes(monkeypatch)
    files = _sample_repo_files()

    # Seed pre-revalidated memory: mark one duplicate style finding dismissed, one open recurring
    dismissed_fp = compute_finding_fingerprint({
        "file_path": "app/routes/users.py",
        "category": "quality",
        "title": "Reuse existing helper 'hash_identifier' instead of redefining 'hash_identifier'",
    })
    progress_stages: list[str] = []

    compiled = graph_module.build_multi_agent_review_graph()
    result = graph_module.run_review_workflow(
        {
            "files": files,
            "focus_files": ["app/routes/users.py"],
            "repository": "octocat/demo",
            "branch": "main",
            "commit_sha": "sha-multi-1",
            "use_llm": False,
            "memory_summary": {
                "repository_id": 1,
                "memory_enabled": True,
                "relevant_memories": [],
                "recurring_issues": [],
                "repeated_vulnerabilities": [],
                "dismissed_fingerprints": [dismissed_fp],
                "addressed_memories": [],
                "still_present_in_current_commit": [],
                "resolved_since_last_review": [],
            },
        },
        compiled_graph=compiled,
        on_progress=progress_stages.append,
    )

    report = result["report"]
    assert "Running multi-agent analysis" in progress_stages
    assert report["status"] == "completed"
    assert report["ai_review_status"] == "completed"

    # All 4 specialized agents ran cleanly
    telemetry = report["agent_execution"]
    assert telemetry["succeeded_agents"] == 4
    assert telemetry["failed_agents"] == 0
    agent_names = {a["agent_name"] for a in telemetry["agents"]}
    assert agent_names == {
        "SecurityAgent",
        "BugDetectionAgent",
        "PerformanceAgent",
        "ArchitectureAgent",
    }

    # Check specialized findings landed cleanly
    titles = [f["title"] for f in report["ai_findings"]]
    assert any("yaml.load" in t for t in titles)
    assert any("SQL injection" in t for t in titles)
    assert any("N+1 database query" in t for t in titles)
    assert any("Blocking 'time.sleep()" in t for t in titles)
    assert any("extra_kw" in t or "Unexpected keyword" in t for t in titles)

    # Dismissed memory finding was suppressed from ai_findings
    assert not any("Reuse existing helper 'hash_identifier'" in t for t in titles)

    # Intelligent report fields populated and Phase 10/12 compatibility preserved
    assert report["repository_architecture"]["repository"] == "octocat/demo"
    assert len(report["cross_file_bugs"]) >= 1
    assert len(report["security_findings_detailed"]) >= 1
    assert len(report["performance_findings"]) >= 2
    assert len(report["remediation_order"]) >= 1
    assert report["remediation_order"][0]["priority"] == 1
    assert report["remediation_order"][0]["severity"] in ("critical", "high")


def test_coordinator_isolates_failed_agent_and_preserves_other_findings(monkeypatch):
    _stub_non_phase13_nodes(monkeypatch)

    def _boom(_state):
        raise RuntimeError("Simulated PerformanceAgent crash")

    monkeypatch.setattr(specialized_agents, "_run_performance_agent", _boom)

    # Also test main build_review_graph() routing when enable_multi_agent=True
    compiled = graph_module.build_review_graph()
    result = graph_module.run_review_workflow(
        {
            "files": _sample_repo_files(),
            "focus_files": ["app/routes/users.py"],
            "repository": "octocat/demo",
            "branch": "main",
            "commit_sha": "sha-partial",
            "enable_multi_agent": True,
            "use_llm": False,
        },
        compiled_graph=compiled,
    )

    report = result["report"]
    assert report["status"] == "partial"
    assert report["ai_review_status"] == "partial"
    assert report["agent_execution"]["succeeded_agents"] == 3
    assert report["agent_execution"]["failed_agents"] == 1
    assert any("Simulated PerformanceAgent crash" in err for err in report["errors"])
    # Findings from SecurityAgent & BugDetectionAgent remain intact
    assert len(report["security_findings_detailed"]) >= 1
    assert len(report["cross_file_bugs"]) >= 1


def test_coordinator_conflict_resolution_and_llm_grounding(monkeypatch):
    # 1. Conflict resolution merges duplicate findings on same (file_path, line)
    resolved, conflicts = _resolve_finding_conflicts([
        {
            "category": "bug",
            "severity": "medium",
            "confidence": 0.7,
            "title": "SQL injection query string risk",
            "description": "Unsafe query",
            "file_path": "app/dao.py",
            "line": 10,
            "evidence": "cursor.execute(f'...')",
            "recommendation": "Avoid f-string SQL.",
            "agent_name": "BugDetectionAgent",
        },
        {
            "category": "security",
            "severity": "critical",
            "confidence": 0.95,
            "title": "SQL injection query string vulnerability",
            "description": "Untrusted input flows into SQL",
            "file_path": "app/dao.py",
            "line": 10,
            "evidence": "cursor.execute(f'...')",
            "recommendation": "Use bound SQL parameters.",
            "agent_name": "SecurityAgent",
        },
    ])
    assert conflicts == 1
    assert len(resolved) == 1
    assert resolved[0]["severity"] == "critical"
    assert resolved[0]["category"] == "security"
    assert "BugDetectionAgent" in resolved[0]["recommendation"]

    # 2. LLM grounding drops hallucinated file paths & aggregates token_usage
    _stub_non_phase13_nodes(monkeypatch)
    monkeypatch.setattr(specialized_agents, "get_llm", lambda: object())

    def _fake_invoke(_llm, _prompt, _inputs, _schema, *, operation_name):
        return (
            SpecializedLLMAgentResponse(
                findings=[
                    SpecializedLLMFinding(
                        category="security",
                        severity="high",
                        confidence=0.9,
                        title=f"{operation_name} verified issue",
                        description="Real issue",
                        file_path="app/routes/users.py",
                        line=5,
                        evidence="cfg = yaml.load(raw_yaml)",
                        recommendation="Use safe_load.",
                    ),
                    SpecializedLLMFinding(
                        category="bug",
                        severity="high",
                        confidence=0.9,
                        title="Hallucinated file",
                        description="Does not exist",
                        file_path="app/does_not_exist.py",
                        line=1,
                        evidence="nope",
                        recommendation="nope",
                    ),
                ],
                optimization_suggestions=[
                    SpecializedLLMOptimization(
                        file_path="app/routes/users.py",
                        title=f"{operation_name} opt",
                        explanation="Batch DB access",
                    )
                ],
                observations=[f"{operation_name} checked architecture"],
            ),
            [],
            {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        )

    monkeypatch.setattr(
        specialized_agents,
        "invoke_structured_with_fallback",
        _fake_invoke,
    )

    compiled = graph_module.build_multi_agent_review_graph()
    result = graph_module.run_review_workflow(
        {
            "files": _sample_repo_files(),
            "focus_files": ["app/routes/users.py"],
            "repository": "octocat/demo",
            "branch": "main",
            "commit_sha": "sha-llm",
            "use_llm": True,
        },
        compiled_graph=compiled,
    )

    report = result["report"]
    # 4 specialists * 150 tokens = 600 total tokens tracked
    assert report["agent_execution"]["token_usage"]["total_tokens"] == 600
    assert all(
        f["file_path"] != "app/does_not_exist.py" for f in report["ai_findings"]
    )
