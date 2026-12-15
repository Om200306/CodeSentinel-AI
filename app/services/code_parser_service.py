import ast
import re
from pathlib import PurePosixPath

from app.schemas.repository_context import (
    ClassSymbol,
    FileAnalysisSummary,
    FunctionSymbol,
    ImportEdge,
)

_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:([\w{},\s*]+)\s+from\s+)?['"]([^'"]+)['"]|require\(\s*['"]([^'"]+)['"]\s*\))"""
)
_JS_FUNC_RE = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(async\s+)?function\s+(\w+)\s*\(([^)]*)\)"
)
_JS_ARROW_RE = re.compile(
    r"^(?:export\s+)?(?:const|let)\s+(\w+)\s*=\s*(async\s+)?\(([^)]*)\)\s*=>"
)
_JS_CLASS_RE = re.compile(
    r"^(?:export\s+)?class\s+(\w+)(?:\s+extends\s+(\w+))?"
)


def _unparse_annotation(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except (ValueError, TypeError):
        return None


def _extract_call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _resolve_python_import(
    source_file: str,
    module: str | None,
    level: int,
    known_files: set[str],
) -> str | None:
    parts: list[str] = []
    if level > 0:
        source_dir = list(PurePosixPath(source_file).parent.parts)
        up = level - 1
        if up > len(source_dir):
            return None
        base_parts = source_dir[: len(source_dir) - up] if up > 0 else source_dir
        parts.extend(base_parts)
    if module:
        parts.extend(module.split("."))

    if not parts:
        return None

    candidate_py = "/".join(parts) + ".py"
    if candidate_py in known_files:
        return candidate_py

    candidate_init = "/".join(parts) + "/__init__.py"
    if candidate_init in known_files:
        return candidate_init

    return None


def _resolve_js_import(
    source_file: str,
    specifier: str,
    known_files: set[str],
) -> str | None:
    if specifier.startswith("@/"):
        rel = specifier[2:]
        source_parts = PurePosixPath(source_file).parts
        prefixes = ["frontend/src", "src", ""]
        if "src" in source_parts:
            idx = source_parts.index("src")
            prefixes.insert(0, "/".join(source_parts[: idx + 1]))
        candidate_bases = [
            f"{prefix}/{rel}".lstrip("/") for prefix in prefixes
        ]
    elif specifier.startswith("."):
        base_dir = PurePosixPath(source_file).parent
        resolved_parts: list[str] = []
        for part in (*base_dir.parts, *PurePosixPath(specifier).parts):
            if part in ("", "."):
                continue
            if part == "..":
                if resolved_parts:
                    resolved_parts.pop()
            else:
                resolved_parts.append(part)
        candidate_bases = ["/".join(resolved_parts)]
    else:
        return None

    extensions = ("", ".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx", "/index.js")
    for base in candidate_bases:
        for ext in extensions:
            candidate = f"{base}{ext}"
            if candidate in known_files:
                return candidate
    return None


class CodeParserService:
    """AST and language-aware structural parser for repository files."""

    def parse_file(
        self,
        *,
        file_path: str,
        language: str,
        content: str,
        known_files: set[str] | None = None,
    ) -> FileAnalysisSummary:
        known = known_files or set()
        lang_lower = language.lower()
        line_count = len(content.splitlines())

        if lang_lower == "python" or file_path.lower().endswith(".py"):
            return self._parse_python(file_path, content, line_count, known)
        if lang_lower in ("javascript", "typescript") or file_path.lower().endswith(
            (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
        ):
            return self._parse_js_ts(file_path, language, content, line_count, known)

        return self._parse_generic(file_path, language, content, line_count)

    def _parse_python(
        self,
        file_path: str,
        content: str,
        line_count: int,
        known_files: set[str],
    ) -> FileAnalysisSummary:
        functions: list[FunctionSymbol] = []
        classes: list[ClassSymbol] = []
        imports: list[ImportEdge] = []
        exports: list[str] = []

        try:
            tree = ast.parse(content)
        except SyntaxError:
            return FileAnalysisSummary(
                file_path=file_path,
                language="Python",
                line_count=line_count,
                role=self._classify_role(file_path, content, []),
            )

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    resolved = _resolve_python_import(
                        file_path,
                        alias.name,
                        0,
                        known_files,
                    )
                    imports.append(
                        ImportEdge(
                            source_file=file_path,
                            module=alias.name,
                            imported_names=[alias.asname or alias.name],
                            resolved_file=resolved,
                            is_relative=False,
                            line=node.lineno,
                        )
                    )
            elif isinstance(node, ast.ImportFrom):
                mod_name = node.module or ""
                resolved = _resolve_python_import(
                    file_path,
                    node.module,
                    node.level,
                    known_files,
                )
                imports.append(
                    ImportEdge(
                        source_file=file_path,
                        module=f"{'.' * node.level}{mod_name}",
                        imported_names=[alias.name for alias in node.names],
                        resolved_file=resolved,
                        is_relative=node.level > 0,
                        line=node.lineno,
                    )
                )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn = self._extract_py_function(node, file_path, class_name=None)
                functions.append(fn)
                if not node.name.startswith("_"):
                    exports.append(node.name)
            elif isinstance(node, ast.ClassDef):
                method_names: list[str] = []
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        method_names.append(item.name)
                        functions.append(
                            self._extract_py_function(item, file_path, class_name=node.name)
                        )
                classes.append(
                    ClassSymbol(
                        name=node.name,
                        file_path=file_path,
                        start_line=node.lineno,
                        end_line=node.end_lineno or node.lineno,
                        bases=[
                            b for b in (_unparse_annotation(base) for base in node.bases) if b
                        ],
                        methods=method_names,
                        decorators=[
                            d
                            for d in (
                                _unparse_annotation(dec) for dec in node.decorator_list
                            )
                            if d
                        ],
                    )
                )
                if not node.name.startswith("_"):
                    exports.append(node.name)

        role = self._classify_role(file_path, content, imports)
        return FileAnalysisSummary(
            file_path=file_path,
            language="Python",
            line_count=line_count,
            role=role,
            functions=functions,
            classes=classes,
            imports=imports,
            exports=exports,
        )

    @staticmethod
    def _extract_py_function(
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        file_path: str,
        class_name: str | None,
    ) -> FunctionSymbol:
        params: list[str] = [arg.arg for arg in node.args.posonlyargs]
        params.extend(arg.arg for arg in node.args.args)
        if node.args.vararg:
            params.append(f"*{node.args.vararg.arg}")
        params.extend(arg.arg for arg in node.args.kwonlyargs)
        if node.args.kwarg:
            params.append(f"**{node.args.kwarg.arg}")

        calls: list[str] = []
        seen_calls: set[str] = set()
        has_try_except = False
        for child in ast.walk(node):
            if isinstance(child, ast.Try):
                has_try_except = True
            elif isinstance(child, ast.Call):
                call_name = _extract_call_name(child.func)
                if call_name and call_name not in seen_calls:
                    seen_calls.add(call_name)
                    calls.append(call_name)

        return FunctionSymbol(
            name=node.name,
            file_path=file_path,
            start_line=node.lineno,
            end_line=node.end_lineno or node.lineno,
            parameters=params,
            return_annotation=_unparse_annotation(node.returns),
            is_async=isinstance(node, ast.AsyncFunctionDef),
            is_method=class_name is not None,
            class_name=class_name,
            calls=calls,
            decorators=[
                d for d in (_unparse_annotation(dec) for dec in node.decorator_list) if d
            ],
            has_try_except=has_try_except,
        )

    def _parse_js_ts(
        self,
        file_path: str,
        language: str,
        content: str,
        line_count: int,
        known_files: set[str],
    ) -> FileAnalysisSummary:
        functions: list[FunctionSymbol] = []
        classes: list[ClassSymbol] = []
        imports: list[ImportEdge] = []
        exports: list[str] = []

        lines = content.splitlines()
        for idx, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            for match in _JS_IMPORT_RE.finditer(stripped):
                specifier = match.group(2) or match.group(3)
                if not specifier:
                    continue
                raw_names = match.group(1) or ""
                imported_names = [
                    name.strip().split(" as ")[0].strip()
                    for name in raw_names.replace("{", "").replace("}", "").split(",")
                    if name.strip()
                ]
                resolved = _resolve_js_import(file_path, specifier, known_files)
                imports.append(
                    ImportEdge(
                        source_file=file_path,
                        module=specifier,
                        imported_names=imported_names,
                        resolved_file=resolved,
                        is_relative=specifier.startswith((".", "@/")),
                        line=idx,
                    )
                )

            fn_match = _JS_FUNC_RE.match(stripped)
            if fn_match:
                is_async = bool(fn_match.group(1))
                fn_name = fn_match.group(2)
                params = [
                    p.strip().split(":")[0].split("=")[0].strip()
                    for p in fn_match.group(3).split(",")
                    if p.strip()
                ]
                functions.append(
                    FunctionSymbol(
                        name=fn_name,
                        file_path=file_path,
                        start_line=idx,
                        end_line=idx,
                        parameters=params,
                        is_async=is_async,
                    )
                )
                if stripped.startswith("export "):
                    exports.append(fn_name)
                continue

            arrow_match = _JS_ARROW_RE.match(stripped)
            if arrow_match:
                fn_name = arrow_match.group(1)
                is_async = bool(arrow_match.group(2))
                params = [
                    p.strip().split(":")[0].split("=")[0].strip()
                    for p in arrow_match.group(3).split(",")
                    if p.strip()
                ]
                functions.append(
                    FunctionSymbol(
                        name=fn_name,
                        file_path=file_path,
                        start_line=idx,
                        end_line=idx,
                        parameters=params,
                        is_async=is_async,
                    )
                )
                if stripped.startswith("export "):
                    exports.append(fn_name)
                continue

            class_match = _JS_CLASS_RE.match(stripped)
            if class_match:
                cls_name = class_match.group(1)
                base_name = class_match.group(2)
                classes.append(
                    ClassSymbol(
                        name=cls_name,
                        file_path=file_path,
                        start_line=idx,
                        end_line=idx,
                        bases=[base_name] if base_name else [],
                    )
                )
                if stripped.startswith("export "):
                    exports.append(cls_name)

        role = self._classify_role(file_path, content, imports)
        return FileAnalysisSummary(
            file_path=file_path,
            language=language,
            line_count=line_count,
            role=role,
            functions=functions,
            classes=classes,
            imports=imports,
            exports=exports,
        )

    def _parse_generic(
        self,
        file_path: str,
        language: str,
        content: str,
        line_count: int,
    ) -> FileAnalysisSummary:
        role = self._classify_role(file_path, content, [])
        return FileAnalysisSummary(
            file_path=file_path,
            language=language,
            line_count=line_count,
            role=role,
        )

    @staticmethod
    def _classify_role(
        file_path: str,
        content: str,
        imports: list[ImportEdge],
    ) -> str:
        lower_path = file_path.lower()
        name = PurePosixPath(lower_path).name
        import_mods = " ".join(edge.module.lower() for edge in imports)

        if "test" in lower_path or name.startswith("test_") or name.endswith(
            (".test.ts", ".test.tsx", ".spec.ts", ".test.mjs")
        ):
            return "test"
        if name in ("main.py", "app.py", "main.tsx", "index.tsx", "celery_app.py") or (
            bool(re.search(r'^\s*if\s+__name__\s*==\s*[\'"]__main__[\'"]\s*:', content, re.MULTILINE))
        ):
            return "entrypoint"
        if "/routes/" in lower_path or "apirouter" in content.lower():
            return "api_route"
        if "/models/" in lower_path or "declarativebase" in content.lower():
            return "model"
        if "/schemas/" in lower_path or "basemodel" in import_mods:
            return "schema"
        if "/agents/" in lower_path or "stategraph" in content.lower():
            return "agent"
        if "/tasks/" in lower_path or ".task(" in content:
            return "task"
        if "/services/" in lower_path or "/api/" in lower_path:
            return "service"
        if "/pages/" in lower_path or "/components/" in lower_path:
            return "ui_component"
        if "config" in name or name in ("settings.py",):
            return "config"
        return "module"


code_parser_service = CodeParserService()
