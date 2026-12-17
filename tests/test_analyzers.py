import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from app.agents.nodes.code_analyzer import code_analyzer_node
from app.main import app
from app.services.analyzers.java_analyzer import SemgrepAnalyzer
from app.services.analyzers.javascript_analyzer import JavaScriptAnalyzer
from app.services.analyzers.python_analyzer import PythonAnalyzer
from app.services.analyzers.subprocess_utils import (
    AnalyzerExecutionError,
    run_subprocess_command,
)
from app.services.analyzers.typescript_analyzer import TypeScriptAnalyzer


def test_run_subprocess_command_returns_completed_process(monkeypatch):
    expected = subprocess.CompletedProcess(
        args=["echo", "ok"],
        returncode=0,
        stdout="[]",
        stderr="",
    )
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: expected)

    result = run_subprocess_command(["echo", "ok"], tool_name="ruff")

    assert isinstance(result, subprocess.CompletedProcess)
    assert result.returncode == 0
    assert result.stdout == "[]"


def test_run_subprocess_command_rejects_string_return(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: "raw string")

    with pytest.raises(AnalyzerExecutionError, match="expected CompletedProcess"):
        run_subprocess_command(["eslint"], tool_name="eslint")


def test_run_subprocess_command_handles_timeout(monkeypatch):
    def _timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(
            cmd=["ruff", "check"],
            timeout=30,
            output="",
            stderr="timed out while scanning",
        )

    monkeypatch.setattr(subprocess, "run", _timeout)

    with pytest.raises(AnalyzerExecutionError) as exc_info:
        run_subprocess_command(["ruff", "check"], tool_name="ruff", timeout=30)

    assert exc_info.value.timed_out is True
    assert exc_info.value.tool == "ruff"
    assert "timed out" in str(exc_info.value).lower()
    assert "timed out while scanning" in exc_info.value.stderr


def test_run_subprocess_command_handles_missing_executable(monkeypatch):
    def _missing(*_args, **_kwargs):
        raise FileNotFoundError("No such file or directory: 'semgrep'")

    monkeypatch.setattr(subprocess, "run", _missing)

    with pytest.raises(AnalyzerExecutionError) as exc_info:
        run_subprocess_command(["semgrep"], tool_name="semgrep")

    assert exc_info.value.tool == "semgrep"
    assert "not found" in str(exc_info.value).lower()


def test_run_subprocess_command_handles_unexpected_exception(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(subprocess, "run", _boom)

    with pytest.raises(AnalyzerExecutionError, match="Operation not permitted"):
        run_subprocess_command(["eslint"], tool_name="eslint")


def test_python_analyzer_returns_findings_and_preserves_completed_process(monkeypatch):
    analyzer = PythonAnalyzer()

    def _fake_run(command, **_kwargs):
        if "ruff" in command:
            return subprocess.CompletedProcess(
                args=command,
                returncode=1,
                stdout=json.dumps([
                    {
                        "code": "F401",
                        "message": "unused import",
                        "location": {"row": 1, "column": 1},
                    }
                ]),
                stderr="",
            )
        return subprocess.CompletedProcess(
            args=command,
            returncode=1,
            stdout=json.dumps({
                "results": [
                    {
                        "test_id": "B101",
                        "issue_severity": "LOW",
                        "issue_text": "Use of assert detected.",
                        "line_number": 3,
                        "col_offset": 4,
                    }
                ]
            }),
            stderr="[main] INFO running",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)

    cmd_result = analyzer._run_command(["python", "-m", "ruff"])
    assert hasattr(cmd_result, "returncode")

    findings = analyzer.analyze("import os\nassert True\n", "app/sample.py")
    assert len(findings) == 2
    assert findings[0]["tool"] == "ruff"
    assert findings[0]["rule_id"] == "F401"
    assert findings[1]["tool"] == "bandit"
    assert findings[1]["rule_id"] == "B101"


def test_python_analyzer_raises_on_nonzero_tool_error(monkeypatch):
    analyzer = PythonAnalyzer()

    def _fake_run(command, **_kwargs):
        return subprocess.CompletedProcess(
            args=command,
            returncode=2,
            stdout="",
            stderr="ruff failed: invalid config",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)

    with pytest.raises(AnalyzerExecutionError) as exc_info:
        analyzer.analyze("x = 1\n", "app/sample.py")

    assert exc_info.value.returncode == 2
    assert "invalid config" in exc_info.value.stderr


def test_javascript_analyzer_handles_completed_process_and_null_rule_id(monkeypatch):
    analyzer = JavaScriptAnalyzer()
    monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/npx")

    eslint_payload = [
        {
            "messages": [
                {
                    "ruleId": "no-unused-vars",
                    "severity": 2,
                    "message": "'x' is assigned a value but never used.",
                    "line": 1,
                    "column": 7,
                },
                {
                    "ruleId": None,
                    "severity": 1,
                    "message": "Parsing warning",
                    "line": 2,
                    "column": 1,
                },
            ]
        }
    ]
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            args=command,
            returncode=1,
            stdout=json.dumps(eslint_payload),
            stderr="",
        ),
    )

    findings = analyzer.analyze("const x = 1;\n", "src/index.js")
    assert len(findings) == 2
    assert findings[0]["severity"] == "HIGH"
    assert findings[0]["rule_id"] == "no-unused-vars"
    assert findings[1]["severity"] == "LOW"
    assert findings[1]["rule_id"] == "UNKNOWN"


def test_javascript_analyzer_fails_cleanly_on_missing_npx_and_bad_json(monkeypatch):
    analyzer = JavaScriptAnalyzer()

    monkeypatch.setattr("shutil.which", lambda _name: None)
    with pytest.raises(AnalyzerExecutionError, match="npx is not installed"):
        analyzer.analyze("const x = 1;", "src/index.js")

    monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/npx")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="not-json",
            stderr="",
        ),
    )
    with pytest.raises(AnalyzerExecutionError, match="Invalid ESLint JSON output"):
        analyzer.analyze("const x = 1;", "src/index.js")


def test_typescript_and_semgrep_analyzers_use_single_dot_extensions(
    tmp_path, monkeypatch
):
    (tmp_path / "eslint.config.js").write_text("export default [];\n", encoding="utf-8")
    ts_analyzer = TypeScriptAnalyzer(project_root=str(tmp_path))

    seen_commands: list[list[str]] = []

    def _fake_run(command, **_kwargs):
        seen_commands.append(command)
        return subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout="[]" if "eslint" in " ".join(command) else "{}",
            stderr="",
        )

    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", _fake_run)

    ts_analyzer.analyze("const x: number = 1;", "src/app.ts")
    assert any(part.endswith("source.ts") for part in seen_commands[0])

    semgrep_analyzer = SemgrepAnalyzer()
    semgrep_analyzer.analyze("class Main {}", "src/Main.java")
    assert any(part.endswith("source.java") for part in seen_commands[1])


def test_code_analyzer_node_continues_after_single_file_failure(monkeypatch):
    def _fake_analyze(code, language, file_path):
        if file_path == "broken.js":
            raise AnalyzerExecutionError(
                "eslint timed out after 30s",
                tool="eslint",
                timed_out=True,
            )
        return {
            "file_path": file_path,
            "language": language,
            "total_findings": 1,
            "findings": [
                {
                    "tool": "ruff",
                    "rule_id": "F401",
                    "severity": "LOW",
                    "message": "unused import",
                    "file_path": file_path,
                    "line": 1,
                    "column": 1,
                    "category": "code_quality",
                    "suggestion": None,
                }
            ],
        }

    monkeypatch.setattr(
        "app.agents.nodes.code_analyzer.code_analyzer.analyze_code",
        _fake_analyze,
    )

    state = {
        "files": [
            {"file_path": "broken.js", "language": "JavaScript", "content": "let a = 1;"},
            {"file_path": "good.py", "language": "Python", "content": "import os\n"},
        ],
        "errors": ["existing error"],
    }

    output = code_analyzer_node(state)

    assert len(output["static_findings"]) == 1
    assert output["static_findings"][0]["file_path"] == "good.py"
    assert output["errors"] == [
        "existing error",
        "broken.js : eslint timed out after 30s",
    ]


def test_review_analyze_endpoint_handles_value_error_cleanly():
    from types import SimpleNamespace

    from app.api.dependencies import get_current_user

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, username="dev", role="developer", is_active=True
    )
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/review/analyze",
                json={
                    "code": "const x = 1;",
                    "language": "typescript",
                    "file_path": "test.py",
                },
            )
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 400
    assert "TypeScriptAnalyzer supports only .ts and .tsx files" in resp.json()["detail"]


def test_eslint_with_existing_flat_config_js_mjs_cjs_and_monorepo(tmp_path):
    """Real ESLint 10 execution using existing flat configs without modifying the repo."""
    # Root config (.cjs) + nested monorepo package config (.mjs)
    (tmp_path / "eslint.config.cjs").write_text(
        'module.exports = [{ rules: { "no-var": "error" } }];\n',
        encoding="utf-8",
    )
    pkg_dir = tmp_path / "packages" / "web"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "eslint.config.mjs").write_text(
        'export default [{ rules: { "no-eval": "error" } }];\n',
        encoding="utf-8",
    )

    js_analyzer = JavaScriptAnalyzer(project_root=tmp_path)

    # Root file picks up root eslint.config.cjs (no-var)
    root_before = set(tmp_path.iterdir())
    root_findings = js_analyzer.analyze("var x = 1;\neval('1');\n", "root.js")
    assert set(tmp_path.iterdir()) == root_before
    assert any(f["rule_id"] == "no-var" for f in root_findings)
    assert not any(f["rule_id"] == "no-eval" for f in root_findings)

    # Nested monorepo file picks up packages/web/eslint.config.mjs (no-eval)
    pkg_before = set(pkg_dir.iterdir())
    pkg_findings = js_analyzer.analyze("var x = 1;\neval('1');\n", "packages/web/src/app.js")
    assert set(pkg_dir.iterdir()) == pkg_before
    assert any(f["rule_id"] == "no-eval" for f in pkg_findings)
    assert pkg_findings[0]["file_path"] == "packages/web/src/app.js"


def test_eslint_without_configuration_generates_temp_flat_config_for_js_and_ts(tmp_path):
    """Real ESLint 10 runs cleanly on JS and TS repos lacking eslint.config.* without modifying repo."""
    js_analyzer = JavaScriptAnalyzer(project_root=tmp_path)
    ts_analyzer = TypeScriptAnalyzer(project_root=tmp_path)

    js_findings = js_analyzer.analyze("const unused = 1;\neval('1+1');\n", "src/index.js")
    assert list(tmp_path.iterdir()) == []
    assert any(f["rule_id"] == "no-eval" and f["severity"] == "HIGH" for f in js_findings)
    assert all(f["file_path"] == "src/index.js" for f in js_findings)

    ts_findings = ts_analyzer.analyze("const x: any = 1;\neval('2+2');\n", "src/index.ts")
    assert list(tmp_path.iterdir()) == []
    assert any(f["rule_id"] == "no-eval" for f in ts_findings)
    assert any(f["rule_id"] == "@typescript-eslint/no-explicit-any" for f in ts_findings)


def test_eslint_with_legacy_configuration_uses_temp_flat_config(tmp_path, caplog):
    """Legacy .eslintrc.json is detected once, logged, and linted via temp Flat Config."""
    caplog.set_level("WARNING")
    (tmp_path / ".eslintrc.json").write_text(
        json.dumps({"rules": {"no-eval": "error"}}),
        encoding="utf-8",
    )

    js_analyzer = JavaScriptAnalyzer(project_root=tmp_path)
    findings = js_analyzer.analyze("eval('1+1');\n", "legacy.js")

    assert any(f["rule_id"] == "no-eval" for f in findings)
    assert any("Legacy ESLint configuration" in rec.message for rec in caplog.records)
    assert not (tmp_path / "eslint.config.mjs").exists()


def test_code_analyzer_node_deduplicates_eslint_config_errors_across_js_files(monkeypatch):
    """Analyzer execution/config errors are separated from lint findings and not repeated per file."""
    def _broken_config_analyze(code, language, file_path):
        raise AnalyzerExecutionError(
            "eslint failed with exit code 2: Invalid eslint.config.js",
            tool="eslint",
            returncode=2,
            error_kind="config_error",
            config_key="mem:./eslint.config.js",
        )

    monkeypatch.setattr(
        "app.agents.nodes.code_analyzer.code_analyzer.analyze_code",
        _broken_config_analyze,
    )

    state = {
        "files": [
            {"file_path": "a.js", "language": "JavaScript", "content": "const a = 1;"},
            {"file_path": "b.js", "language": "JavaScript", "content": "const b = 2;"},
            {"file_path": "c.ts", "language": "TypeScript", "content": "const c: number = 3;"},
        ],
        "errors": [],
    }

    output = code_analyzer_node(state)
    assert output["static_findings"] == []
    assert len(output["errors"]) == 1
    assert "Invalid eslint.config.js" in output["errors"][0]
