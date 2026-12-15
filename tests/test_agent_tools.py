import time

from app.agents.tools import build_repository_tools, get_file_findings
from app.services import embedding_service as emb_module
from app.services import rag_service as rag_module
from app.services.agent_tool_service import RepositoryToolToolkit
from app.services.embedding_service import EmbeddingService
from app.services.rag_service import InMemoryVectorStore, RAGService
from app.services.repository_context_service import RepositoryContextService


def _build_sample_toolkit(monkeypatch=None, **toolkit_kwargs):
    files = [
        {
            "file_path": "app/main.py",
            "language": "Python",
            "content": (
                "from app.services.auth_service import AuthService, verify_user\n\n"
                "def handler(token: str) -> bool:\n"
                "    svc = AuthService()\n"
                "    return verify_user(token) and svc.is_active()\n"
            ),
        },
        {
            "file_path": "app/services/auth_service.py",
            "language": "Python",
            "content": (
                "# API key leak check: ghp_1234567890abcdef123456\n"
                "class AuthService:\n"
                "    def is_active(self) -> bool:\n"
                "        return True\n\n"
                "def verify_user(token: str) -> bool:\n"
                "    return len(token) > 5\n"
            ),
        },
        {
            "file_path": ".env",
            "language": "Text",
            "content": "SECRET_KEY=super-secret-value\n",
        },
    ]
    ctx = RepositoryContextService().build_context_from_files(
        repository="octocat/secure-repo",
        branch="main",
        commit_sha="sha-tools-1",
        files=[f for f in files if f["file_path"] != ".env"],
    )

    rag = RAGService(store=InMemoryVectorStore())
    if monkeypatch is not None:
        emb = EmbeddingService()
        monkeypatch.setattr(
            emb, "resolve_provider_and_model", lambda: ("local", "local-hash-128")
        )
        monkeypatch.setattr(emb_module, "embedding_service", emb)
        monkeypatch.setattr(rag_module, "embedding_service", emb)
        rag.index_files(
            repository_name=ctx.repository,
            branch=ctx.branch,
            commit_sha=ctx.commit_sha,
            files=[f for f in files if f["file_path"] != ".env"],
        )

    previous = [
        {
            "file_path": "app/main.py",
            "category": "security",
            "severity": "medium",
            "title": "Previous finding",
        },
        {
            "file_path": "app/services/auth_service.py",
            "category": "quality",
            "severity": "low",
            "title": "Old docstring note",
        },
    ]
    toolkit = RepositoryToolToolkit(
        ctx=ctx,
        files=files,
        previous_findings=previous,
        rag=rag,
        **toolkit_kwargs,
    )
    return toolkit


def test_all_nine_read_only_tools_and_langchain_wrappers(monkeypatch):
    toolkit = _build_sample_toolkit(monkeypatch=monkeypatch)

    files_res = toolkit.execute_tool("search_repository_files", {"pattern": "auth"})
    assert files_res["ok"] is True
    assert files_res["data"][0]["file_path"] == "app/services/auth_service.py"

    read_res = toolkit.execute_tool(
        "read_repository_file",
        {"file_path": "app/services/auth_service.py", "start_line": 1, "end_line": 4},
    )
    assert read_res["ok"] is True
    assert "[REDACTED_GITHUB_TOKEN]" in read_res["data"]["content"]
    assert "ghp_1234567890abcdef123456" not in read_res["data"]["content"]

    fn_res = toolkit.execute_tool("search_function_definitions", {"symbol_name": "verify_user"})
    assert fn_res["ok"] is True
    assert fn_res["data"][0]["file_path"] == "app/services/auth_service.py"

    cls_res = toolkit.execute_tool("search_class_definitions", {"symbol_name": "AuthService"})
    assert cls_res["ok"] is True
    assert cls_res["data"][0]["name"] == "AuthService"

    ref_res = toolkit.execute_tool("find_symbol_references", {"symbol_name": "verify_user"})
    assert ref_res["ok"] is True
    assert any(item["file_path"] == "app/main.py" for item in ref_res["data"])

    dep_res = toolkit.execute_tool("inspect_file_dependencies", {"file_path": "app/main.py"})
    assert dep_res["ok"] is True
    assert "app/services/auth_service.py" in dep_res["data"]["imports"]

    rag_res = toolkit.execute_tool(
        "retrieve_code_chunks",
        {"query": "verify token", "focus_files": ["app/main.py"], "top_k": 3},
    )
    assert rag_res["ok"] is True
    assert len(rag_res["data"]) >= 1
    assert all(chunk["repository_name"] == "octocat/secure-repo" for chunk in rag_res["data"])

    prev_res = toolkit.execute_tool("get_previous_review_findings", {"file_path": "app/main.py"})
    assert prev_res["ok"] is True
    assert len(prev_res["data"]) == 1
    assert prev_res["data"][0]["title"] == "Previous finding"

    arch_res = toolkit.execute_tool("get_repository_architecture", {})
    assert arch_res["ok"] is True
    assert arch_res["data"]["repository"] == "octocat/secure-repo"

    # Legacy tool + build_repository_tools wrapper remain intact
    legacy_out = get_file_findings.invoke({"file_path": "app/main.py", "findings": [{"file_path": "app/main.py", "id": 1}]})
    assert len(legacy_out) == 1

    _, lc_tools = build_repository_tools(ctx=toolkit.ctx, files=list(toolkit._files.values()))
    assert len(lc_tools) == 9
    by_name = {t.name: t for t in lc_tools}
    lc_out = by_name["search_repository_files"].invoke({"pattern": "main"})
    assert lc_out["ok"] is True
    assert lc_out["data"][0]["file_path"] == "app/main.py"


def test_tool_security_blocks_traversal_secrets_unknown_args_and_bounds():
    toolkit = _build_sample_toolkit(
        max_tool_calls=15,
        max_output_chars=320,
        max_read_lines=2,
    )

    # Path traversal and secret file rejection
    for bad_path in ("../.env", "/etc/passwd", "app\\main.py", ".env", "secrets/id_rsa"):
        res = toolkit.execute_tool("read_repository_file", {"file_path": bad_path})
        assert res["ok"] is False
        assert "Invalid tool arguments" in res["error"]

    # Unknown tool & unexpected extra argument rejected cleanly
    assert toolkit.execute_tool("run_shell", {"cmd": "ls"})["ok"] is False
    bad_extra = toolkit.execute_tool(
        "search_repository_files",
        {"pattern": "main", "unexpected_field": "x"},
    )
    assert bad_extra["ok"] is False
    assert "Invalid tool arguments" in bad_extra["error"]


def test_tool_budget_line_limit_truncation_and_timeout():
    toolkit = _build_sample_toolkit(
        max_tool_calls=2,
        max_output_chars=180,
        max_read_lines=2,
        timeout_seconds=0.05,
    )

    # 1. Line range capped by max_read_lines & truncated output when needed
    res1 = toolkit.execute_tool(
        "read_repository_file",
        {"file_path": "app/services/auth_service.py", "start_line": 1, "end_line": 50},
    )
    assert res1["ok"] is True
    assert res1["truncated"] is True or res1["data"]["lines_truncated"] is True

    # 2. Timeout enforcement on slow tool call
    toolkit._registry["slow_probe"] = (
        toolkit._registry["get_repository_architecture"][0],
        lambda _p: time.sleep(0.25),
        "slow",
    )
    timeout_res = toolkit.execute_tool("slow_probe", {})
    assert timeout_res["ok"] is False
    assert "timed out" in timeout_res["error"]

    # 3. Call budget exceeded on 3rd call (including failed calls)
    over_budget = toolkit.execute_tool("get_repository_architecture", {})
    assert over_budget["ok"] is False
    assert "limit" in over_budget["error"].lower()
