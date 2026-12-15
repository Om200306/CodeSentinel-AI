import subprocess
from pathlib import Path

from app.services.analyzers.eslint_config import run_eslint_analysis
from app.services.analyzers.subprocess_utils import run_subprocess_command

_ALLOWED_JS_EXTENSIONS = {".js", ".jsx", ".mjs", ".cjs"}


class JavaScriptAnalyzer:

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
            cwd=cwd,
        )

    def analyze(self, code: str, file_path: str):
        extension = Path(file_path).suffix.lower()
        if extension not in _ALLOWED_JS_EXTENSIONS:
            extension = ".js"

        return run_eslint_analysis(
            code=code,
            file_path=file_path,
            extension=extension,
            is_typescript=False,
            run_command_fn=lambda cmd, cwd: self._run_command(cmd, tool_name="eslint", cwd=cwd),
            project_root=self.project_root,
        )


javascriptanalyzer = JavaScriptAnalyzer()
