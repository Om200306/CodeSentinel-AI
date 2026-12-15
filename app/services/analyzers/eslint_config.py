from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from app.config import settings
from app.services.analyzers.subprocess_utils import (
    AnalyzerExecutionError,
    ensure_exit_code,
)

logger = logging.getLogger(__name__)

FLAT_CONFIG_FILENAMES: tuple[str, ...] = (
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.cjs",
)

LEGACY_CONFIG_FILENAMES: tuple[str, ...] = (
    ".eslintrc",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.json",
    ".eslintrc.yml",
    ".eslintrc.yaml",
)

_SKIP_DIRS: frozenset[str] = frozenset({
    "node_modules",
    ".git",
    "venv",
    ".venv",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
})

_CODESENTINEL_ROOT = Path(__file__).resolve().parents[3]

_DEFAULT_JS_GLOBALS = (
    'console: "readonly", '
    'process: "readonly", '
    'Buffer: "readonly", '
    'module: "readonly", '
    'require: "readonly", '
    'exports: "readonly", '
    '__dirname: "readonly", '
    '__filename: "readonly", '
    'window: "readonly", '
    'document: "readonly", '
    'fetch: "readonly", '
    'URL: "readonly", '
    'setTimeout: "readonly", '
    'clearTimeout: "readonly", '
    'setInterval: "readonly", '
    'clearInterval: "readonly", '
    'Promise: "readonly", '
    'globalThis: "readonly"'
)


def _normalize_rel_path(file_path: str, project_root: Path | None = None) -> PurePosixPath:
    raw = file_path.replace("\\", "/").strip()
    if project_root is not None:
        try:
            candidate = Path(file_path)
            if candidate.is_absolute():
                resolved_root = project_root.resolve()
                resolved_file = candidate.resolve()
                rel = resolved_file.relative_to(resolved_root)
                raw = rel.as_posix()
        except ValueError:
            pass
    parts = [p for p in PurePosixPath(raw).parts if p not in ("", ".", "..", "/")]
    if not parts:
        return PurePosixPath("source")
    return PurePosixPath(*parts)


def _ancestor_dirs(rel_path: PurePosixPath) -> list[str]:
    parent = rel_path.parent
    dirs: list[str] = []
    curr = parent
    while True:
        curr_str = curr.as_posix()
        dirs.append("." if curr_str in ("", ".") else curr_str)
        if curr_str in ("", "."):
            break
        curr = curr.parent
    return dirs


def _find_typescript_eslint_entry(project_root: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if project_root is not None:
        candidates.append(
            project_root.resolve() / "node_modules" / "typescript-eslint" / "dist" / "index.js"
        )
    candidates.append(
        _CODESENTINEL_ROOT / "node_modules" / "typescript-eslint" / "dist" / "index.js"
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _find_local_eslint_bin(project_root: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if project_root is not None:
        candidates.append(project_root.resolve() / "node_modules" / ".bin" / "eslint")
    candidates.append(_CODESENTINEL_ROOT / "node_modules" / ".bin" / "eslint")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def build_default_flat_config(
    *,
    is_typescript: bool = False,
    project_root: Path | None = None,
) -> str:
    """Build a self-contained ESLint 10 Flat Config string without modifying the target repo."""
    if is_typescript:
        ts_entry = _find_typescript_eslint_entry(project_root)
        if ts_entry is not None:
            ts_uri = ts_entry.as_uri()
            return (
                f'import tseslint from "{ts_uri}";\n\n'
                "export default [\n"
                "  {\n"
                '    files: ["**/*.ts", "**/*.tsx"],\n'
                "    languageOptions: {\n"
                "      parser: tseslint.parser,\n"
                "      parserOptions: {\n"
                '        ecmaVersion: "latest",\n'
                '        sourceType: "module",\n'
                "        ecmaFeatures: { jsx: true },\n"
                "      },\n"
                f"      globals: {{ {_DEFAULT_JS_GLOBALS} }},\n"
                "    },\n"
                "    plugins: {\n"
                '      "@typescript-eslint": tseslint.plugin,\n'
                "    },\n"
                "    rules: {\n"
                '      "@typescript-eslint/no-unused-vars": "warn",\n'
                '      "@typescript-eslint/no-explicit-any": "warn",\n'
                '      "no-unreachable": "error",\n'
                '      "no-dupe-keys": "error",\n'
                '      "no-duplicate-case": "error",\n'
                '      "no-eval": "error",\n'
                '      "no-implied-eval": "error",\n'
                '      "eqeqeq": "warn",\n'
                '      "no-var": "warn",\n'
                "    },\n"
                "  },\n"
                "];\n"
            )

    return (
        "export default [\n"
        "  {\n"
        '    files: ["**/*.js", "**/*.jsx", "**/*.mjs", "**/*.cjs"],\n'
        "    languageOptions: {\n"
        '      ecmaVersion: "latest",\n'
        '      sourceType: "module",\n'
        "      parserOptions: {\n"
        "        ecmaFeatures: { jsx: true },\n"
        "      },\n"
        f"      globals: {{ {_DEFAULT_JS_GLOBALS} }},\n"
        "    },\n"
        "    rules: {\n"
        '      "no-unused-vars": "warn",\n'
        '      "no-undef": "error",\n'
        '      "no-unreachable": "error",\n'
        '      "no-constant-condition": "warn",\n'
        '      "no-dupe-keys": "error",\n'
        '      "no-duplicate-case": "error",\n'
        '      "no-eval": "error",\n'
        '      "no-implied-eval": "error",\n'
        '      "eqeqeq": "warn",\n'
        '      "no-var": "warn",\n'
        "    },\n"
        "  },\n"
        "];\n"
    )


@dataclass(frozen=True)
class ESLintConfigResolution:
    mode: str  # "existing_disk", "existing_memory", "generated_default"
    cache_key: str
    base_dir: str = "."
    config_path: Path | None = None
    config_filename: str = "eslint.config.mjs"
    config_content: str | None = None
    legacy_config_path: str | None = None


@dataclass
class ESLintRepoContext:
    """Discovers and caches ESLint configuration once per repository (monorepo-aware)."""

    project_root: Path | None = None
    repo_files: list[dict[str, Any]] | None = None
    _scanned: bool = field(default=False, init=False)
    _disk_flat_configs: dict[str, Path] = field(default_factory=dict, init=False)
    _memory_flat_configs: dict[str, tuple[str, str]] = field(default_factory=dict, init=False)
    _legacy_configs: dict[str, str] = field(default_factory=dict, init=False)
    _resolution_cache: dict[tuple[str, bool], ESLintConfigResolution] = field(
        default_factory=dict, init=False
    )
    _logged_notices: set[str] = field(default_factory=set, init=False)

    def _ensure_scanned(self) -> None:
        if self._scanned:
            return
        self._scanned = True

        if self.project_root is not None and self.project_root.exists():
            root = self.project_root.resolve()
            for current_root, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
                rel_dir = Path(current_root).relative_to(root).as_posix()
                dir_key = "." if rel_dir in ("", ".") else rel_dir

                file_set = set(files)
                for cfg_name in FLAT_CONFIG_FILENAMES:
                    if cfg_name in file_set:
                        self._disk_flat_configs[dir_key] = Path(current_root) / cfg_name
                        break

                for legacy_name in LEGACY_CONFIG_FILENAMES:
                    if legacy_name in file_set:
                        self._legacy_configs[dir_key] = (
                            legacy_name if dir_key == "." else f"{dir_key}/{legacy_name}"
                        )
                        break

                if dir_key not in self._legacy_configs and "package.json" in file_set:
                    try:
                        pkg_data = json.loads(
                            (Path(current_root) / "package.json").read_text(encoding="utf-8")
                        )
                        if isinstance(pkg_data, dict) and "eslintConfig" in pkg_data:
                            self._legacy_configs[dir_key] = (
                                "package.json#eslintConfig"
                                if dir_key == "."
                                else f"{dir_key}/package.json#eslintConfig"
                            )
                    except (OSError, ValueError):
                        pass

        if self.repo_files:
            candidates_by_dir: dict[str, dict[str, str]] = {}
            for item in self.repo_files:
                raw_path = str(item.get("file_path") or "").strip()
                if not raw_path:
                    continue
                norm = _normalize_rel_path(raw_path, self.project_root)
                dir_key = "." if norm.parent.as_posix() in ("", ".") else norm.parent.as_posix()
                filename = norm.name
                content = item.get("content")
                if filename in FLAT_CONFIG_FILENAMES and isinstance(content, str):
                    if settings.ALLOW_UNTRUSTED_REPO_ESLINT_CONFIG:
                        candidates_by_dir.setdefault(dir_key, {})[filename] = content
                    else:
                        logger.warning(
                            "Ignoring untrusted repository ESLint config '%s'; using safe default Flat Config.",
                            norm.as_posix(),
                        )
                elif filename in LEGACY_CONFIG_FILENAMES:
                    self._legacy_configs.setdefault(dir_key, norm.as_posix())
                elif filename == "package.json" and isinstance(content, str):
                    try:
                        pkg_data = json.loads(content)
                        if isinstance(pkg_data, dict) and "eslintConfig" in pkg_data:
                            self._legacy_configs.setdefault(
                                dir_key, f"{norm.as_posix()}#eslintConfig"
                            )
                    except ValueError:
                        pass

            for dir_key, by_name in candidates_by_dir.items():
                for cfg_name in FLAT_CONFIG_FILENAMES:
                    if cfg_name in by_name:
                        self._memory_flat_configs[dir_key] = (cfg_name, by_name[cfg_name])
                        break

    def resolve_for_file(self, file_path: str, *, is_typescript: bool) -> ESLintConfigResolution:
        """Resolve the nearest ESLint Flat Config for file_path, or generate a temp default."""
        self._ensure_scanned()
        rel_path = _normalize_rel_path(file_path, self.project_root)
        ancestors = _ancestor_dirs(rel_path)
        file_dir = ancestors[0]
        cache_key = (file_dir, is_typescript)

        cached = self._resolution_cache.get(cache_key)
        if cached is not None:
            return cached

        for dir_key in ancestors:
            if dir_key in self._disk_flat_configs:
                cfg_path = self._disk_flat_configs[dir_key]
                resolution = ESLintConfigResolution(
                    mode="existing_disk",
                    cache_key=f"disk:{cfg_path}",
                    base_dir=dir_key,
                    config_path=cfg_path,
                    config_filename=cfg_path.name,
                )
                self._resolution_cache[cache_key] = resolution
                return resolution

            if dir_key in self._memory_flat_configs:
                cfg_name, cfg_content = self._memory_flat_configs[dir_key]
                resolution = ESLintConfigResolution(
                    mode="existing_memory",
                    cache_key=f"mem:{dir_key}/{cfg_name}",
                    base_dir=dir_key,
                    config_filename=cfg_name,
                    config_content=cfg_content,
                )
                self._resolution_cache[cache_key] = resolution
                return resolution

        legacy_hit = next(
            (self._legacy_configs[d] for d in ancestors if d in self._legacy_configs),
            None,
        )
        notice_key = f"default:{legacy_hit or 'none'}"
        if notice_key not in self._logged_notices:
            self._logged_notices.add(notice_key)
            if legacy_hit:
                logger.warning(
                    "Legacy ESLint configuration (%s) detected; ESLint 10 requires Flat Config. "
                    "Using temporary default eslint.config.mjs without modifying the repository.",
                    legacy_hit,
                )
            else:
                logger.info(
                    "No eslint.config.* found in repository; using temporary default Flat Config."
                )

        resolution = ESLintConfigResolution(
            mode="generated_default",
            cache_key=f"default:ts={is_typescript}",
            base_dir=".",
            config_filename="eslint.config.mjs",
            config_content=build_default_flat_config(
                is_typescript=is_typescript,
                project_root=self.project_root,
            ),
            legacy_config_path=legacy_hit,
        )
        self._resolution_cache[cache_key] = resolution
        return resolution


_REPO_ESLINT_CONTEXT: contextvars.ContextVar[ESLintRepoContext | None] = (
    contextvars.ContextVar("repo_eslint_context", default=None)
)


@contextlib.contextmanager
def eslint_repo_context(
    files: list[dict[str, Any]] | None = None,
    project_root: str | Path | None = None,
) -> Iterator[ESLintRepoContext]:
    """Scope an ESLintRepoContext to a single repository analysis run."""
    root_path = Path(project_root).resolve() if project_root is not None else None
    ctx = ESLintRepoContext(project_root=root_path, repo_files=files)
    token = _REPO_ESLINT_CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        _REPO_ESLINT_CONTEXT.reset(token)


def get_active_eslint_context(project_root: Path | None = None) -> ESLintRepoContext:
    active = _REPO_ESLINT_CONTEXT.get()
    if active is not None:
        return active
    return ESLintRepoContext(project_root=project_root)


def _is_config_error_output(stderr: str, stdout: str) -> bool:
    combined = f"{stderr}\n{stdout}".lower()
    markers = (
        "eslint couldn't find",
        "eslint.config.",
        "cannot find package",
        "cannot find module",
        "err_module_not_found",
        "error while loading",
        "configerror",
        "configuration",
    )
    return any(marker in combined for marker in markers)


def run_eslint_analysis(
    *,
    code: str,
    file_path: str,
    extension: str,
    is_typescript: bool,
    run_command_fn: Callable[[list[str], Path | None], subprocess.CompletedProcess[str]],
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Run ESLint 10 on a single source file using repo Flat Config or a temp default config."""
    eslint_bin = shutil.which("eslint")
    npx_path = shutil.which("npx")

    if not eslint_bin and not npx_path:
        raise AnalyzerExecutionError(
            "npx is not installed.",
            tool="eslint",
            error_kind="missing_tool",
        )

    if eslint_bin:
        cmd_prefix = [eslint_bin]
    else:
        local_bin = _find_local_eslint_bin(project_root)
        if local_bin is not None:
            cmd_prefix = [str(local_bin)]
        else:
            cmd_prefix = [npx_path, "--no-install", "eslint"]  # type: ignore[list-item]

    ctx = get_active_eslint_context(project_root=project_root)
    resolution = ctx.resolve_for_file(file_path, is_typescript=is_typescript)
    rel_path = _normalize_rel_path(file_path, project_root)

    with tempfile.TemporaryDirectory(prefix="eslint-") as temp_dir_str:
        temp_dir = Path(temp_dir_str)
        parent_parts = [
            p for p in rel_path.parent.parts if p not in ("", ".", "..", "/")
        ]
        target_dir = temp_dir.joinpath(*parent_parts) if parent_parts else temp_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        source_file = target_dir / f"source{extension}"
        source_file.write_text(code, encoding="utf-8")

        if resolution.mode == "existing_disk" and resolution.config_path is not None:
            config_path = resolution.config_path
        else:
            if resolution.base_dir not in ("", "."):
                cfg_dir = temp_dir.joinpath(
                    *[p for p in PurePosixPath(resolution.base_dir).parts if p not in ("", ".", "..")]
                )
                cfg_dir.mkdir(parents=True, exist_ok=True)
            else:
                cfg_dir = temp_dir
            config_path = cfg_dir / resolution.config_filename
            config_path.write_text(resolution.config_content or "export default [];\n", encoding="utf-8")

        command = [
            *cmd_prefix,
            "--config",
            str(config_path),
            str(source_file),
            "--format",
            "json",
        ]

        result = run_command_fn(command, temp_dir)
        try:
            ensure_exit_code(result, tool_name="eslint", allowed_codes=(0, 1))
        except AnalyzerExecutionError as exc:
            if (
                exc.returncode == 2
                and (
                    resolution.mode != "generated_default"
                    or _is_config_error_output(exc.stderr, exc.stdout)
                )
            ):
                exc.error_kind = "config_error"
                exc.config_key = resolution.cache_key
            raise

        try:
            reports = json.loads(result.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise AnalyzerExecutionError(
                "Invalid ESLint JSON output",
                tool="eslint",
                returncode=result.returncode,
                stdout=result.stdout,
                stderr=result.stderr,
            ) from exc

        findings: list[dict[str, Any]] = []
        for report in reports:
            for message in report.get("messages", []):
                severity = "HIGH" if message.get("severity") == 2 else "LOW"
                findings.append({
                    "tool": "eslint",
                    "rule_id": message.get("ruleId") or "UNKNOWN",
                    "severity": severity,
                    "message": message.get("message", ""),
                    "file_path": file_path,
                    "line": message.get("line"),
                    "column": message.get("column"),
                    "category": "code_quality",
                    "suggestion": None,
                })

        return findings
