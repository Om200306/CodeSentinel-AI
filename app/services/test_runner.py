import ast
import builtins
import keyword
import os
import re
import subprocess
import symtable
import tempfile
import time
from pathlib import Path, PurePosixPath

from app.config import settings

DOCKER_IMAGE = "codesentinel-python-sandbox:1.0"

MAX_SOURCE_FILES = 50
MAX_FILE_SIZE = 500_000
MAX_TOTAL_SIZE = 5_000_000
MAX_TESTS = 20
MAX_TEST_CODE_SIZE = 100_000
TEST_TIMEOUT = 30

_CODE_FENCE_RE = re.compile(
    r"^\s*```[a-zA-Z0-9_-]*\r?\n(.*?)\r?\n```\s*$",
    re.DOTALL,
)
_STRUCTURAL_ESCAPE_RE = re.compile(r"\\(\\|r\\n|n|r|t)")
_FULL_ESCAPE_RE = re.compile(r"""\\(r\\n|[nrt\\'"])""")
_BUILTIN_NAMES = frozenset(dir(builtins))


def strip_markdown_code_fences(code: str) -> str:
    """Remove outer markdown code fences if present."""
    match = _CODE_FENCE_RE.match(code)
    if match:
        return match.group(1)
    return code


def _is_valid_python_module(code: str) -> bool:
    """Return True if code parses as Python without looking like an escaped single line."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False

    # A leading comment followed by literal "\n" parses as an empty module.
    return not (not tree.body and "\n" not in code and "\\n" in code)


def _unescape_structural(code: str) -> str:
    """Decode literal newline/tab escape sequences while preserving quotes and backslashes."""
    mapping = {
        "\\": "\\\\",
        "r\\n": "\n",
        "n": "\n",
        "r": "\n",
        "t": "\t",
    }
    return _STRUCTURAL_ESCAPE_RE.sub(lambda m: mapping[m.group(1)], code)


def _unescape_full(code: str) -> str:
    """Decode double-escaped JSON string sequences including escaped quotes."""
    mapping = {
        "r\\n": "\n",
        "n": "\n",
        "r": "\n",
        "t": "\t",
        "\\": "\\",
        '"': '"',
        "'": "'",
    }
    return _FULL_ESCAPE_RE.sub(lambda m: mapping[m.group(1)], code)


def normalize_python_test_code(code: str) -> str:
    """Normalize LLM-emitted Python test code by stripping fences and unescaping newlines."""
    if not code:
        return code

    stripped = strip_markdown_code_fences(code)
    if _is_valid_python_module(stripped):
        return stripped

    for transform in (_unescape_structural, _unescape_full):
        candidate = strip_markdown_code_fences(transform(stripped))
        if _is_valid_python_module(candidate):
            return candidate

    return stripped


def _find_unresolved_names(code: str) -> set[str]:
    """Find global symbols referenced in code that are neither bound nor imported."""
    table = symtable.symtable(code, "<generated_test>", "exec")
    module_bound = {
        sym.get_name()
        for sym in table.get_symbols()
        if sym.is_assigned() or sym.is_imported() or sym.is_parameter()
    }
    referenced: set[str] = set()

    def _walk(sym_table: symtable.SymbolTable, is_module: bool = False) -> None:
        for sym in sym_table.get_symbols():
            if is_module:
                if sym.is_referenced() and not (
                    sym.is_assigned() or sym.is_imported() or sym.is_parameter()
                ):
                    referenced.add(sym.get_name())
            elif sym.is_global() and not sym.is_local():
                referenced.add(sym.get_name())
        for child in sym_table.get_children():
            _walk(child, False)

    _walk(table, True)
    return referenced - module_bound


def _extract_target_names(target: ast.AST) -> set[str]:
    """Extract bound identifier names from an assignment target AST node."""
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for elt in target.elts:
            names.update(_extract_target_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _extract_target_names(target.value)
    return set()


def _extract_top_level_definitions(source_code: str) -> set[str]:
    """Return top-level function, class, and variable names defined in a Python module."""
    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return set()

    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names.update(_extract_target_names(target))
        elif isinstance(node, ast.AnnAssign):
            names.update(_extract_target_names(node.target))
    return names


def _file_path_to_module_name(file_path: str | None) -> str | None:
    """Convert a relative Python file path into an importable dotted module name."""
    if not file_path or not file_path.lower().endswith(".py"):
        return None

    parts = list(PurePosixPath(file_path).parts)
    if not parts:
        return None

    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    else:
        parts[-1] = parts[-1][:-3]

    if not parts:
        return None

    if any(not part.isidentifier() or keyword.iskeyword(part) for part in parts):
        return None

    return ".".join(parts)


def _insert_imports(code: str, tree: ast.Module, imports: list[str]) -> str:
    """Insert import lines after any module docstring and __future__ imports."""
    insert_after_line = 0
    for node in tree.body:
        is_docstring = (
            insert_after_line == 0
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )
        is_future = isinstance(node, ast.ImportFrom) and node.module == "__future__"
        if is_docstring or is_future:
            insert_after_line = node.end_lineno or node.lineno
        else:
            break

    import_block = "\n".join(imports)
    if insert_after_line == 0:
        return f"{import_block}\n\n{code.lstrip('\n')}"

    lines = code.splitlines(keepends=True)
    prefix = "".join(lines[:insert_after_line])
    if not prefix.endswith("\n"):
        prefix += "\n"
    suffix = "".join(lines[insert_after_line:])
    return f"{prefix}{import_block}\n{suffix}"


def prepare_python_test_code(
    test_code: str,
    target_file_path: str | None,
    python_files: list[dict],
) -> str:
    """Normalize generated test code and inject missing pytest or target-module imports."""
    code = normalize_python_test_code(test_code)
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code

    unresolved = _find_unresolved_names(code) - _BUILTIN_NAMES
    if not unresolved:
        return code

    imports_to_add: list[str] = []
    if "pytest" in unresolved:
        imports_to_add.append("import pytest")

    has_wildcard = any(
        isinstance(node, ast.ImportFrom)
        and any(alias.name == "*" for alias in node.names)
        for node in ast.walk(tree)
    )
    remaining = unresolved - {"pytest"}

    if remaining and not has_wildcard and target_file_path:
        target_file = next(
            (f for f in python_files if f.get("file_path") == target_file_path),
            None,
        )
        module_name = _file_path_to_module_name(target_file_path)
        if target_file is not None and module_name:
            defined = _extract_top_level_definitions(target_file.get("content", ""))
            missing_symbols = sorted(name for name in remaining if name in defined)
            if missing_symbols:
                imports_to_add.append(
                    f"from {module_name} import {', '.join(missing_symbols)}"
                )

    if not imports_to_add:
        return code

    return _insert_imports(code, tree, imports_to_add)


class PythonDockerTestRunner:

    def _safe_path(self, filename: str) -> Path:

        relative = PurePosixPath(filename)

        if (
            relative.is_absolute()
            or not relative.parts
            or ".." in relative.parts
            or "\\" in filename
        ):
            raise ValueError(
                f"Unsafe file path: {filename}"
            )

        return Path(*relative.parts)

    def run_tests(
        self,
        files: list[dict],
        generated_tests: list[dict]
    ) -> dict:

        python_files = [
            file for file in files
            if file.get("language", "").lower() == "python"
            and file.get("file_path", "").lower().endswith(".py")
        ]

        pytest_tests = [
            test for test in generated_tests
            if test.get("framework", "").lower() in {
                "pytest",
                "python"
            }
        ]

        if not pytest_tests:
            return {
                "status": "skipped",
                "reason": "No Python tests were generated.",
                "total_generated_tests": 0
            }

        if len(python_files) > MAX_SOURCE_FILES:
            raise ValueError("Too many source files.")

        if len(pytest_tests) > MAX_TESTS:
            raise ValueError("Too many generated test files.")

        total_size = 0

        for file in python_files:
            content = file.get("content", "")

            if not isinstance(content, str):
                raise ValueError("Invalid source content.")

            size = len(content.encode("utf-8"))

            if size > MAX_FILE_SIZE:
                raise ValueError(
                    f"Source file too large: {file['file_path']}"
                )

            total_size += size

        prepared_tests: list[str] = []
        for test in pytest_tests:
            code = test.get("test_code", "")

            if not isinstance(code, str):
                raise ValueError("Invalid generated test code.")

            if len(code.encode("utf-8")) > MAX_TEST_CODE_SIZE:
                raise ValueError("Generated test is too large.")

            total_size += len(code.encode("utf-8"))
            prepared_tests.append(
                prepare_python_test_code(
                    code,
                    test.get("file_path"),
                    python_files,
                )
            )

        if total_size > MAX_TOTAL_SIZE:
            raise ValueError("Total test workspace is too large.")

        start_time = time.monotonic()

        sandbox_parent = settings.SANDBOX_WORK_DIR
        if sandbox_parent:
            Path(sandbox_parent).mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(
            prefix="codesentinel-",
            dir=sandbox_parent,
        ) as temp_dir:

            workspace = Path(temp_dir)

            # Make the workspace readable by the
            # non-root Docker user.
            os.chmod(workspace, 0o755)

            for file in python_files:

                relative_path = self._safe_path(
                    file["file_path"]
                )

                destination = workspace / relative_path

                destination.parent.mkdir(
                    parents=True,
                    exist_ok=True
                )

                destination.write_text(
                    file.get("content", ""),
                    encoding="utf-8"
                )

                os.chmod(destination, 0o644)

            tests_dir = workspace / "tests"
            tests_dir.mkdir(exist_ok=True)

            for index, prepared_code in enumerate(prepared_tests):

                test_path = (
                    tests_dir /
                    f"test_generated_{index}.py"
                )

                test_path.write_text(
                    prepared_code,
                    encoding="utf-8"
                )

                os.chmod(test_path, 0o644)

            command = [
                "docker", "run", "--rm",

                "--network", "none",

                "--memory", "256m",
                "--memory-swap", "256m",
                "--cpus", "1",
                "--pids-limit", "64",

                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=64m",

                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",

                "--user", "10001:10001",

                "-e", "HOME=/tmp",
                "-e", "PYTHONDONTWRITEBYTECODE=1",
                "-e", "PYTHONPATH=/workspace",

                "--mount",
                f"type=bind,src={workspace},dst=/workspace,readonly",

                "-w", "/workspace",

                DOCKER_IMAGE,

                "python", "-m", "pytest",
                "-q",
                "-p", "no:cacheprovider",
                "tests"
            ]

            try:

                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=TEST_TIMEOUT,
                    check=False
                )

                duration = round(
                    time.monotonic() - start_time,
                    2
                )

                return {
                    "status": (
                        "passed"
                        if result.returncode == 0
                        else "failed"
                    ),
                    "exit_code": result.returncode,
                    "stdout": result.stdout[-12000:],
                    "stderr": result.stderr[-12000:],
                    "duration_seconds": duration,
                    "total_generated_tests": len(pytest_tests)
                }

            except subprocess.TimeoutExpired as exc:

                return {
                    "status": "timeout",
                    "stdout": str(exc.stdout or "")[-12000:],
                    "stderr": str(exc.stderr or "")[-12000:],
                    "duration_seconds": round(
                        time.monotonic() - start_time,
                        2
                    ),
                    "total_generated_tests": len(pytest_tests)
                }

            except FileNotFoundError as exc:

                return {
                    "status": "error",
                    "reason": (
                        "Docker CLI is not installed or "
                        "not available in this environment."
                    ),
                    "details": str(exc)
                }
