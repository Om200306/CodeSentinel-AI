import json
import subprocess
import sys
import tempfile
from pathlib import Path

from app.services.analyzers.subprocess_utils import (
    AnalyzerExecutionError,
    ensure_exit_code,
    run_subprocess_command,
)


class PythonAnalyzer:

    def _run_command(
        self,
        command: list[str],
        *,
        tool_name: str = "python-analyzer",
    ) -> subprocess.CompletedProcess[str]:
        return run_subprocess_command(command, tool_name=tool_name, timeout=30)

    def analyze(self, code: str, file_path: str):

        findings = []

        with tempfile.TemporaryDirectory() as temp_dir:

            source_file = Path(temp_dir) / "source.py"

            source_file.write_text(
                code,
                encoding="utf-8",
            )

            # Run Ruff
            ruff_result = self._run_command(
                [
                    sys.executable,
                    "-m",
                    "ruff",
                    "check",
                    "--output-format=json",
                    str(source_file),
                ],
                tool_name="ruff",
            )
            ensure_exit_code(ruff_result, tool_name="ruff", allowed_codes=(0, 1))

            try:
                ruff_results = json.loads(ruff_result.stdout or "[]")
            except json.JSONDecodeError as exc:
                raise AnalyzerExecutionError(
                    "Invalid Ruff JSON output",
                    tool="ruff",
                    returncode=ruff_result.returncode,
                    stdout=ruff_result.stdout,
                    stderr=ruff_result.stderr,
                ) from exc

            for issue in ruff_results:

                location = issue.get("location", {})

                findings.append({
                    "tool": "ruff",
                    "rule_id": issue.get("code") or "UNKNOWN",
                    "severity": "LOW",
                    "message": issue.get("message", ""),
                    "file_path": file_path,
                    "line": location.get("row"),
                    "column": location.get("column"),
                    "category": "code_quality",
                    "suggestion": None,
                })

            # Run Bandit
            bandit_result = self._run_command(
                [
                    sys.executable,
                    "-m",
                    "bandit",
                    "-f",
                    "json",
                    str(source_file),
                ],
                tool_name="bandit",
            )
            ensure_exit_code(bandit_result, tool_name="bandit", allowed_codes=(0, 1))

            try:
                bandit_results = json.loads(bandit_result.stdout or "{}")
            except json.JSONDecodeError as exc:
                raise AnalyzerExecutionError(
                    "Invalid Bandit JSON output",
                    tool="bandit",
                    returncode=bandit_result.returncode,
                    stdout=bandit_result.stdout,
                    stderr=bandit_result.stderr,
                ) from exc

            for issue in bandit_results.get("results", []):

                findings.append({
                    "tool": "bandit",
                    "rule_id": issue.get("test_id") or "UNKNOWN",
                    "severity": issue.get("issue_severity", "LOW"),
                    "message": issue.get("issue_text", ""),
                    "file_path": file_path,
                    "line": issue.get("line_number"),
                    "column": issue.get("col_offset"),
                    "category": "security",
                    "suggestion": None,
                })

        return findings


python_analyzer = PythonAnalyzer()
