import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.services.analyzers.subprocess_utils import (
    AnalyzerExecutionError,
    ensure_exit_code,
    run_subprocess_command,
)


class SemgrepAnalyzer:

    def _run_command(
        self,
        command: list[str],
        *,
        tool_name: str = "semgrep",
    ) -> subprocess.CompletedProcess[str]:
        return run_subprocess_command(command, tool_name=tool_name, timeout=60)

    def analyze(self, code: str, file_path: str):

        findings = []

        semgrep_path = shutil.which("semgrep")

        if not semgrep_path:
            raise AnalyzerExecutionError(
                "Semgrep is not installed",
                tool="semgrep",
            )

        extension = Path(file_path).suffix

        if not extension:
            raise ValueError("File extension is required")

        with tempfile.TemporaryDirectory(
            prefix="semgrep-",
        ) as temp_dir:

            source_file = Path(temp_dir) / f"source{extension}"

            source_file.write_text(
                code,
                encoding="utf-8",
            )

            result = self._run_command(
                [
                    semgrep_path,
                    "scan",
                    "--config",
                    "p/default",
                    "--json",
                    str(source_file),
                ],
                tool_name="semgrep",
            )
            ensure_exit_code(result, tool_name="semgrep", allowed_codes=(0, 1))

            try:
                reports = json.loads(result.stdout or "{}")
            except json.JSONDecodeError as exc:
                raise AnalyzerExecutionError(
                    "Invalid Semgrep JSON output",
                    tool="semgrep",
                    returncode=result.returncode,
                    stdout=result.stdout,
                    stderr=result.stderr,
                ) from exc

            for item in reports.get("results", []):

                extra = item.get("extra", {})

                severity = extra.get(
                    "severity", "WARNING"
                ).upper()

                findings.append({
                    "tool": "semgrep",
                    "rule_id": item.get("check_id") or "UNKNOWN",
                    "severity": severity,
                    "message": extra.get("message", ""),
                    "file_path": file_path,
                    "line": item.get("start", {}).get("line"),
                    "column": item.get("start", {}).get("col"),
                    "category": "security",
                    "suggestion": extra.get("fix"),
                })

        return findings


semgerpanalyzer = SemgrepAnalyzer()
