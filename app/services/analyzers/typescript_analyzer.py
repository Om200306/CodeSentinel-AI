import subprocess
from pathlib import Path

from app.services.analyzers.eslint_config import run_eslint_analysis
from app.services.analyzers.subprocess_utils import run_subprocess_command


class TypeScriptAnalyzer:

    def __init__(self, project_root: str | Path | None = None):
        self.project_root = Path(project_root).resolve() if project_root is not None else None

    def _run_command(
        self,
        command: list[str],
        *,
        tool_name: str = "eslint",
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return run_subprocess_command(
            command,
            tool_name=tool_name,
            timeout=30,
            cwd=cwd if cwd is not None else self.project_root,
        )

    def analyze(self, code: str, file_path: str):
        extension = Path(file_path).suffix.lower()

        if extension not in [".ts", ".tsx"]:
            raise ValueError(
                "TypeScriptAnalyzer supports only .ts and .tsx files"
            )

        return run_eslint_analysis(
            code=code,
            file_path=file_path,
            extension=extension,
            is_typescript=True,
            run_command_fn=lambda cmd, cwd: self._run_command(cmd, tool_name="eslint", cwd=cwd),
            project_root=self.project_root,
        )


typescriptanalyzer = TypeScriptAnalyzer()
