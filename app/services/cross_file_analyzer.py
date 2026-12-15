import ast
import logging
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from app.schemas.cross_file import CrossFileAnalysisResult, CrossFileFinding
from app.schemas.repository_context import RepositoryContext

logger = logging.getLogger(__name__)

_PY_BUILTIN_METHODS = {
    "model_dump",
    "model_validate",
    "model_copy",
    "dict",
    "json",
    "copy",
    "schema",
    "model_fields",
    "model_config",
}

_SENSITIVE_SQL_CALLS = {"execute", "executemany", "raw", "text"}
_SENSITIVE_CMD_CALLS = {("os", "system"), ("os", "popen")}
_SUBPROCESS_CALLS = {"run", "Popen", "call", "check_call", "check_output"}
_CUSTOM_GUARD_CALLS = {
    "resolve",
    "abspath",
    "normpath",
    "is_relative_to",
    "commonpath",
    "startswith",
    "basename",
}


@dataclass
class _PyCallableDef:
    name: str
    file_path: str
    line: int
    end_line: int
    posonly_params: list[str] = field(default_factory=list)
    regular_params: list[str] = field(default_factory=list)
    kwonly_params: list[str] = field(default_factory=list)
    defaults_count: int = 0
    kwonly_defaults_count: int = 0
    required_kwonly: list[str] = field(default_factory=list)
    has_vararg: bool = False
    has_kwarg: bool = False
    is_async: bool = False
    is_method: bool = False
    class_name: str | None = None
    return_annotation: str | None = None
    can_return_none: bool = False
    returns_always_none: bool = False
    returned_dict_keys: set[str] | None = None
    explicit_raises: list[tuple[str, int]] = field(default_factory=list)
    tainted_sink_params: dict[str, list[tuple[str, int, str]]] = field(
        default_factory=dict
    )

    @property
    def call_positional_params(self) -> list[str]:
        all_pos = [*self.posonly_params, *self.regular_params]
        if self.is_method and all_pos and all_pos[0] in ("self", "cls"):
            return all_pos[1:]
        return all_pos

    @property
    def min_positional_args(self) -> int:
        pos = self.call_positional_params
        total_pos = len(self.posonly_params) + len(self.regular_params)
        required_total = max(0, total_pos - self.defaults_count)
        offset = 1 if (self.is_method and (self.posonly_params or self.regular_params) and (self.posonly_params + self.regular_params)[0] in ("self", "cls")) else 0
        return max(0, min(len(pos), required_total - offset))

    @property
    def max_positional_args(self) -> int | None:
        if self.has_vararg:
            return None
        return len(self.call_positional_params)

    @property
    def required_kwonly_params(self) -> set[str]:
        return set(self.required_kwonly)

    @property
    def allowed_keyword_params(self) -> set[str]:
        all_pos = [*self.posonly_params, *self.regular_params]
        if self.is_method and all_pos and all_pos[0] in ("self", "cls"):
            all_pos = all_pos[1:]
        pos_kw_eligible = all_pos[len(self.posonly_params):]
        return set(pos_kw_eligible) | set(self.kwonly_params)


@dataclass
class _PyClassDef:
    name: str
    file_path: str
    line: int
    bases: list[str] = field(default_factory=list)
    fields: set[str] = field(default_factory=set)
    required_fields: set[str] = field(default_factory=set)
    methods: dict[str, _PyCallableDef] = field(default_factory=dict)
    decorators: list[str] = field(default_factory=list)
    is_settings: bool = False
    is_model_or_schema: bool = False


@dataclass
class _ParsedModule:
    file_path: str
    content: str
    lines: list[str]
    tree: ast.Module
    functions: dict[str, _PyCallableDef] = field(default_factory=dict)
    classes: dict[str, _PyClassDef] = field(default_factory=dict)
    singleton_instances: dict[str, str] = field(default_factory=dict)  # var -> ClassName
    imports: list[tuple[str, str | None, str, str | None, int]] = field(
        default_factory=list
    )  # (resolved_file, orig_name, local_alias, mod_path, line)


def _is_test_file(file_path: str) -> bool:
    lower = file_path.lower()
    parts = PurePosixPath(lower).parts
    name = PurePosixPath(lower).name
    return "tests" in parts or name.startswith("test_") or name.endswith("_test.py")


def _extract_snippet(lines: list[str], line: int | None, context: int = 1) -> str:
    if not lines or line is None or line < 1:
        return ""
    start = max(1, line - context)
    end = min(len(lines), line + context)
    return "\n".join(
        f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1)
    ).strip()


def _resolve_py_import(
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
    cand_py = "/".join(parts) + ".py"
    if cand_py in known_files:
        return cand_py
    cand_init = "/".join(parts) + "/__init__.py"
    if cand_init in known_files:
        return cand_init
    return None


def _annotation_allows_none(ann: ast.AST | None) -> tuple[bool, bool]:
    """Return (can_return_none, always_none) from a Python return annotation."""
    if ann is None:
        return False, False
    try:
        text = ast.unparse(ann)
    except (ValueError, TypeError):
        return False, False
    stripped = text.strip()
    if stripped == "None":
        return True, True
    if "Optional[" in stripped or "| None" in stripped or "None |" in stripped:
        return True, False
    return False, False


def _expr_references_names(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


def _is_dynamic_sql_expr(expr: ast.AST, tainted_vars: set[str]) -> bool:
    """True when expr dynamically builds SQL strings using tainted variables."""
    names = _expr_references_names(expr)
    if not (names & tainted_vars):
        return False
    if isinstance(expr, ast.JoinedStr):
        return True
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Add, ast.Mod)):
        return True
    if isinstance(expr, ast.Call):
        if (
            isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "format"
        ):
            return True
        if isinstance(expr.func, ast.Name) and expr.func.id == "text" and expr.args:
            return _is_dynamic_sql_expr(expr.args[0], tainted_vars)
    return False


class CrossFileAnalyzer:
    """Deterministic AST-backed cross-file bug, contract, and security analyzer."""

    def analyze(
        self,
        *,
        ctx: RepositoryContext,
        files: list[dict[str, Any]],
        focus_files: list[str] | None = None,
    ) -> list[CrossFileFinding]:
        """Analyze cross-file dependencies across Python modules in files/ctx."""
        file_map: dict[str, str] = {
            f["file_path"]: f["content"]
            for f in files
            if f.get("file_path") and isinstance(f.get("content"), str)
        }
        known_files = set(file_map.keys()) | set(ctx.files.keys())

        modules: dict[str, _ParsedModule] = {}
        for path, content in file_map.items():
            if not path.lower().endswith(".py"):
                continue
            parsed = self._parse_module(path, content, known_files)
            if parsed is not None:
                modules[path] = parsed

        # Resolve inherited class fields across modules where bases exist in repo.
        self._resolve_class_inheritance(modules)

        # Build global symbol index keyed by file_path -> exported names.
        targets = (
            [p for p in focus_files if p in modules]
            if focus_files
            else [p for p in sorted(modules.keys()) if not _is_test_file(p)]
        )

        findings: list[CrossFileFinding] = []
        seen_keys: set[tuple[Any, ...]] = set()

        for caller_path in targets:
            caller_mod = modules[caller_path]
            bindings = self._build_import_bindings(caller_mod, modules)
            for finding in self._inspect_caller_module(caller_mod, bindings, modules):
                dedup_key = (
                    finding.finding_type,
                    finding.file_path,
                    finding.line,
                    finding.symbol,
                    finding.title,
                    tuple(finding.related_files),
                )
                if dedup_key not in seen_keys:
                    seen_keys.add(dedup_key)
                    findings.append(finding)

        return findings

    def _parse_module(
        self,
        file_path: str,
        content: str,
        known_files: set[str],
    ) -> _ParsedModule | None:
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return None

        lines = content.splitlines()
        mod = _ParsedModule(
            file_path=file_path,
            content=content,
            lines=lines,
            tree=tree,
        )

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    resolved = _resolve_py_import(
                        file_path, alias.name, 0, known_files
                    )
                    if resolved:
                        mod.imports.append(
                            (
                                resolved,
                                None,
                                alias.asname or alias.name.split(".")[0],
                                alias.name,
                                node.lineno,
                            )
                        )
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve_py_import(
                    file_path, node.module, node.level, known_files
                )
                if resolved:
                    for alias in node.names:
                        mod.imports.append(
                            (
                                resolved,
                                alias.name,
                                alias.asname or alias.name,
                                node.module or "",
                                node.lineno,
                            )
                        )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_def = self._extract_callable(node, file_path, class_name=None)
                mod.functions[fn_def.name] = fn_def
            elif isinstance(node, ast.ClassDef):
                cls_def = self._extract_class(node, file_path)
                mod.classes[cls_def.name] = cls_def
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                # Detect singleton instantiation: `my_service = MyService(...)`
                cls_name: str | None = None
                if isinstance(node.value.func, ast.Name):
                    cls_name = node.value.func.id
                elif isinstance(node.value.func, ast.Attribute):
                    cls_name = node.value.func.attr
                if cls_name:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            mod.singleton_instances[target.id] = cls_name

        return mod

    def _extract_class(self, node: ast.ClassDef, file_path: str) -> _PyClassDef:
        bases: list[str] = []
        for base in node.bases:
            try:
                bases.append(ast.unparse(base))
            except (ValueError, TypeError):
                pass
        decorators: list[str] = []
        for dec in node.decorator_list:
            try:
                decorators.append(ast.unparse(dec))
            except (ValueError, TypeError):
                pass

        fields: set[str] = set()
        required_fields: set[str] = set()
        methods: dict[str, _PyCallableDef] = {}

        base_names_lower = {b.split(".")[-1].lower() for b in bases}
        dec_lower = " ".join(decorators).lower()
        is_settings = "basesettings" in base_names_lower or node.name == "Settings"
        is_model_or_schema = bool(
            base_names_lower & {"basemodel", "base", "typeddict", "sqlalchemybase"}
            or "dataclass" in dec_lower
        )

        for item in node.body:
            if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                fname = item.target.id
                if not fname.startswith("_") and fname != "model_config":
                    fields.add(fname)
                    if item.value is None and is_model_or_schema:
                        required_fields.add(fname)
            elif isinstance(item, ast.Assign):
                for target in item.targets:
                    if (
                        isinstance(target, ast.Name)
                        and not target.id.startswith("_")
                        and target.id not in ("model_config", "__tablename__", "__table_args__")
                    ):
                        fields.add(target.id)
            elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Collect @property names as accessible attributes.
                is_prop = any(
                    isinstance(d, ast.Name) and d.id == "property"
                    for d in item.decorator_list
                )
                if is_prop:
                    fields.add(item.name)
                if item.name == "__init__":
                    for sub in ast.walk(item):
                        if (
                            isinstance(sub, ast.Assign)
                            and len(sub.targets) == 1
                            and isinstance(sub.targets[0], ast.Attribute)
                            and isinstance(sub.targets[0].value, ast.Name)
                            and sub.targets[0].value.id == "self"
                        ):
                            fields.add(sub.targets[0].attr)
                m_def = self._extract_callable(item, file_path, class_name=node.name)
                methods[m_def.name] = m_def

        return _PyClassDef(
            name=node.name,
            file_path=file_path,
            line=node.lineno,
            bases=bases,
            fields=fields,
            required_fields=required_fields,
            methods=methods,
            decorators=decorators,
            is_settings=is_settings,
            is_model_or_schema=is_model_or_schema,
        )

    def _extract_callable(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        file_path: str,
        class_name: str | None,
    ) -> _PyCallableDef:
        ret_ann: str | None = None
        if node.returns is not None:
            try:
                ret_ann = ast.unparse(node.returns)
            except (ValueError, TypeError):
                ret_ann = None

        ann_none, always_none = _annotation_allows_none(node.returns)
        can_none = ann_none

        # Inspect direct return statements (excluding nested functions).
        dict_key_sets: list[set[str]] = []
        has_non_none_return = False
        has_explicit_none_return = False
        has_non_dict_return = False
        explicit_raises: list[tuple[str, int]] = []

        for child in self._walk_function_body(node):
            if isinstance(child, ast.Return):
                if child.value is None or (
                    isinstance(child.value, ast.Constant) and child.value.value is None
                ):
                    has_explicit_none_return = True
                else:
                    has_non_none_return = True
                    if isinstance(child.value, ast.Dict) and all(
                        isinstance(k, ast.Constant) and isinstance(k.value, str)
                        for k in child.value.keys
                    ):
                        dict_key_sets.append(
                            {
                                k.value
                                for k in child.value.keys
                                if isinstance(k, ast.Constant)
                                and isinstance(k.value, str)
                            }
                        )
                    else:
                        has_non_dict_return = True
            elif isinstance(child, ast.Raise) and child.exc is not None:
                exc_name = None
                if isinstance(child.exc, ast.Call) and isinstance(
                    child.exc.func, ast.Name
                ):
                    exc_name = child.exc.func.id
                elif isinstance(child.exc, ast.Name):
                    exc_name = child.exc.id
                if exc_name and exc_name != "HTTPException":
                    explicit_raises.append((exc_name, child.lineno))

        if has_explicit_none_return and has_non_none_return:
            can_none = True

        returned_dict_keys: set[str] | None = None
        if dict_key_sets and not has_non_dict_return:
            returned_dict_keys = set().union(*dict_key_sets)

        params = [a.arg for a in node.args.posonlyargs] + [a.arg for a in node.args.args]
        tainted_sinks = self._analyze_sink_params(node, params)

        return _PyCallableDef(
            name=node.name,
            file_path=file_path,
            line=node.lineno,
            end_line=node.end_lineno or node.lineno,
            posonly_params=[a.arg for a in node.args.posonlyargs],
            regular_params=[a.arg for a in node.args.args],
            kwonly_params=[a.arg for a in node.args.kwonlyargs],
            defaults_count=len(node.args.defaults),
            kwonly_defaults_count=sum(
                1 for d in node.args.kw_defaults if d is not None
            ),
            required_kwonly=[
                arg.arg
                for arg, default in zip(
                    node.args.kwonlyargs, node.args.kw_defaults, strict=True
                )
                if default is None
            ],
            has_vararg=node.args.vararg is not None,
            has_kwarg=node.args.kwarg is not None,
            is_async=isinstance(node, ast.AsyncFunctionDef),
            is_method=class_name is not None,
            class_name=class_name,
            return_annotation=ret_ann,
            can_return_none=can_none,
            returns_always_none=always_none,
            returned_dict_keys=returned_dict_keys,
            explicit_raises=explicit_raises,
            tainted_sink_params=tainted_sinks,
        )

    @staticmethod
    def _walk_function_body(
        fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> list[ast.AST]:
        """Collect AST nodes inside fn_node in source order without nested defs."""
        collected: list[ast.AST] = []

        def _visit(node: ast.AST) -> None:
            collected.append(node)
            for child in ast.iter_child_nodes(node):
                if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                ):
                    continue
                _visit(child)

        for stmt in fn_node.body:
            _visit(stmt)
        return collected

    def _analyze_sink_params(
        self,
        fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
        params: list[str],
    ) -> dict[str, list[tuple[str, int, str]]]:
        """Track which parameters reach SQL/command/path/eval sinks unsafely."""
        check_params = [
            p for p in params if p not in ("self", "cls", "db", "session")
        ]
        if not check_params:
            return {}

        body_nodes = self._walk_function_body(fn_node)
        has_path_guard = any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr in _CUSTOM_GUARD_CALLS
            for n in body_nodes
        )

        # Propagate 1-hop simple tainted local aliases per parameter.
        sink_map: dict[str, list[tuple[str, int, str]]] = {}
        for param in check_params:
            tainted = {param}
            for stmt in fn_node.body:
                if (
                    isinstance(stmt, ast.Assign)
                    and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                    and (_expr_references_names(stmt.value) & tainted)
                ):
                    tainted.add(stmt.targets[0].id)

            param_sinks: list[tuple[str, int, str]] = []
            for node in body_nodes:
                if not isinstance(node, ast.Call):
                    continue
                line = getattr(node, "lineno", fn_node.lineno)
                call_name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else node.func.id
                    if isinstance(node.func, ast.Name)
                    else ""
                )
                recv_name = (
                    node.func.value.id
                    if isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    else ""
                )

                # SQL Injection: cursor.execute(f"SELECT ... {x}") or text(f"...")
                if (
                    call_name in _SENSITIVE_SQL_CALLS
                    and node.args
                    and _is_dynamic_sql_expr(node.args[0], tainted)
                ):
                        param_sinks.append(
                            (
                                "SQL injection via dynamic query string",
                                line,
                                f"parameter '{param}' reaches {call_name}() dynamically",
                            )
                        )

                # Command Injection: os.system(cmd) / subprocess.*(..., shell=True)
                if (recv_name, call_name) in _SENSITIVE_CMD_CALLS and node.args:
                    if _expr_references_names(node.args[0]) & tainted:
                        param_sinks.append(
                            (
                                "Command injection via OS shell call",
                                line,
                                f"parameter '{param}' reaches {recv_name}.{call_name}()",
                            )
                        )
                elif recv_name == "subprocess" and call_name in _SUBPROCESS_CALLS:
                    shell_true = any(
                        kw.arg == "shell"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                        for kw in node.keywords
                    )
                    if shell_true and node.args and (_expr_references_names(node.args[0]) & tainted):
                        param_sinks.append(
                            (
                                "Command injection via subprocess(shell=True)",
                                line,
                                f"parameter '{param}' reaches subprocess.{call_name}(shell=True)",
                            )
                        )

                # Code execution
                if (
                    call_name in ("eval", "exec")
                    and node.args
                    and (_expr_references_names(node.args[0]) & tainted)
                ):
                        param_sinks.append(
                            (
                                f"Arbitrary code execution via {call_name}()",
                                line,
                                f"parameter '{param}' reaches {call_name}()",
                            )
                        )

                # Path traversal
                if (
                    call_name == "open"
                    and node.args
                    and not has_path_guard
                    and (_expr_references_names(node.args[0]) & tainted)
                ):
                        param_sinks.append(
                            (
                                "Path traversal via unvalidated file open()",
                                line,
                                f"parameter '{param}' reaches open() without containment check",
                            )
                        )

            if param_sinks:
                sink_map[param] = param_sinks

        return sink_map

    @staticmethod
    def _resolve_class_inheritance(modules: dict[str, _ParsedModule]) -> None:
        all_classes: dict[str, _PyClassDef] = {}
        for mod in modules.values():
            for cls_name, cls_def in mod.classes.items():
                all_classes[cls_name] = cls_def

        for mod in modules.values():
            for cls_def in mod.classes.values():
                for base in cls_def.bases:
                    base_short = base.split(".")[-1]
                    parent = all_classes.get(base_short)
                    if parent:
                        cls_def.fields |= parent.fields
                        if parent.is_settings:
                            cls_def.is_settings = True
                        if parent.is_model_or_schema:
                            cls_def.is_model_or_schema = True
                        for m_name, m_def in parent.methods.items():
                            cls_def.methods.setdefault(m_name, m_def)

    def _build_import_bindings(
        self,
        caller_mod: _ParsedModule,
        modules: dict[str, _ParsedModule],
    ) -> dict[str, tuple[str, Any]]:
        """Map local imported aliases to target ('func'|'class'|'instance'|'module', target_obj)."""
        bindings: dict[str, tuple[str, Any]] = {}
        for resolved_file, orig_name, local_alias, _mod_path, _line in caller_mod.imports:
            target_mod = modules.get(resolved_file)
            if not target_mod:
                continue
            if orig_name is None:
                bindings[local_alias] = ("module", target_mod)
                continue
            if orig_name in target_mod.functions:
                bindings[local_alias] = ("func", target_mod.functions[orig_name])
            elif orig_name in target_mod.classes:
                bindings[local_alias] = ("class", target_mod.classes[orig_name])
            elif orig_name in target_mod.singleton_instances:
                cls_name = target_mod.singleton_instances[orig_name]
                cls_def = target_mod.classes.get(cls_name)
                if cls_def:
                    bindings[local_alias] = ("instance", cls_def)
        return bindings

    def _inspect_caller_module(
        self,
        caller_mod: _ParsedModule,
        bindings: dict[str, tuple[str, Any]],
        modules: dict[str, _ParsedModule],
    ) -> list[CrossFileFinding]:
        findings: list[CrossFileFinding] = []
        classes_by_name = {
            cls_name: cls_def
            for m in modules.values()
            for cls_name, cls_def in m.classes.items()
        }

        for node in caller_mod.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                findings.extend(
                    self._inspect_function_body(
                        caller_mod=caller_mod,
                        fn_node=node,
                        bindings=bindings,
                        classes_by_name=classes_by_name,
                        modules=modules,
                    )
                )

        # Also inspect module-level config attribute checks outside functions (if any).
        for node in caller_mod.tree.body:
            if not isinstance(
                node,
                (
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    ast.ClassDef,
                    ast.Import,
                    ast.ImportFrom,
                ),
            ):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Attribute):
                        cfg_finding = self._check_settings_attr(
                            caller_mod, sub, bindings
                        )
                        if cfg_finding:
                            findings.append(cfg_finding)

        return findings

    def _inspect_function_body(
        self,
        *,
        caller_mod: _ParsedModule,
        fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
        bindings: dict[str, tuple[str, Any]],
        classes_by_name: dict[str, _PyClassDef],
        modules: dict[str, _ParsedModule],
    ) -> list[CrossFileFinding]:
        findings: list[CrossFileFinding] = []
        parent_map = self._build_parent_map(fn_node)
        caller_is_async = isinstance(fn_node, ast.AsyncFunctionDef)
        caller_param_names = {
            a.arg for a in (*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs)
            if a.arg not in ("self", "cls", "db", "session")
        }

        # Track variable -> producer callable or class type within this function.
        var_source_fn: dict[str, tuple[_PyCallableDef, int]] = {}
        var_class_type: dict[str, _PyClassDef] = {}
        guarded_none_vars: set[str] = set()

        # Pass 1: collect early-return / assert None guards & typed assignments.
        for stmt in fn_node.body:
            if isinstance(stmt, ast.Assert) and self._is_none_check(stmt.test, expect_not_none=True) or (
                isinstance(stmt, ast.If)
                and self._body_exits(stmt.body)
                and self._is_none_check(stmt.test, expect_not_none=False)
            ):
                guarded_none_vars |= _expr_references_names(stmt.test)

        body_nodes = self._walk_function_body(fn_node)

        for node in body_nodes:
            # Track assignments: `x = imported_fn(...)` or `x = ImportedClass(...)`
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                var_name = node.targets[0].id
                call_node = (
                    node.value.value
                    if isinstance(node.value, ast.Await)
                    else node.value
                )
                if isinstance(call_node, ast.Call):
                    kind, target_obj = self._resolve_call_target(call_node, bindings)
                    if kind == "func" and isinstance(target_obj, _PyCallableDef):
                        var_source_fn[var_name] = (target_obj, getattr(call_node, "lineno", node.lineno))
                        if target_obj.return_annotation:
                            base_ret = target_obj.return_annotation.replace("| None", "").strip()
                            if base_ret in classes_by_name:
                                var_class_type[var_name] = classes_by_name[base_ret]
                    elif kind == "class" and isinstance(target_obj, _PyClassDef):
                        var_class_type[var_name] = target_obj

            # Inspect Call sites across files.
            if isinstance(node, ast.Call):
                kind, target_obj = self._resolve_call_target(node, bindings)
                if kind == "func" and isinstance(target_obj, _PyCallableDef):
                    findings.extend(
                        self._check_callable_contract(
                            caller_mod=caller_mod,
                            fn_node=fn_node,
                            call_node=node,
                            callee=target_obj,
                            parent_map=parent_map,
                            caller_is_async=caller_is_async,
                            caller_param_names=caller_param_names,
                        )
                    )
                elif kind == "class" and isinstance(target_obj, _PyClassDef):
                    findings.extend(
                        self._check_schema_instantiation(
                            caller_mod=caller_mod,
                            call_node=node,
                            cls_def=target_obj,
                        )
                    )

            # Inspect Attribute accesses (Settings mismatch, Optional None deref, Model attr mismatch).
            elif isinstance(node, ast.Attribute):
                cfg_f = self._check_settings_attr(caller_mod, node, bindings)
                if cfg_f:
                    findings.append(cfg_f)

                if isinstance(node.value, ast.Name):
                    vname = node.value.id
                    # Optional / None dereference check
                    if (
                        vname in var_source_fn
                        and vname not in guarded_none_vars
                        and not self._is_attribute_guarded_by_parent(node, vname, parent_map)
                    ):
                        callee_fn, _assign_line = var_source_fn[vname]
                        if callee_fn.can_return_none and not callee_fn.returns_always_none:
                            findings.append(
                                CrossFileFinding(
                                    finding_type="return_contract_mismatch",
                                    category="bug",
                                    severity="high",
                                    confidence=0.88,
                                    title=f"Unchecked None return from '{callee_fn.name}' before '.{node.attr}'",
                                    description=(
                                        f"'{callee_fn.name}' in '{callee_fn.file_path}' can return None, "
                                        f"but '{caller_mod.file_path}' accesses '.{node.attr}' on '{vname}' without a None check."
                                    ),
                                    file_path=caller_mod.file_path,
                                    line=node.lineno,
                                    related_files=[callee_fn.file_path],
                                    related_line=callee_fn.line,
                                    symbol=f"{callee_fn.name} -> .{node.attr}",
                                    evidence=(
                                        f"Caller ({caller_mod.file_path}:{node.lineno}):\n"
                                        f"{_extract_snippet(caller_mod.lines, node.lineno)}\n"
                                        f"Callee ({callee_fn.file_path}:{callee_fn.line}):\n"
                                        f"return_annotation={callee_fn.return_annotation or 'inferred Optional'}"
                                    ),
                                    recommendation=(
                                        f"Guard `if {vname} is None:` before accessing `.{node.attr}` or raise an explicit domain error."
                                    ),
                                )
                            )

                    # Schema / Model attribute mismatch
                    if (
                        vname in var_class_type
                        and isinstance(node.ctx, ast.Load)
                    ):
                        cls_def = var_class_type[vname]
                        if (
                            cls_def.is_model_or_schema
                            and node.attr not in cls_def.fields
                            and node.attr not in cls_def.methods
                            and node.attr not in _PY_BUILTIN_METHODS
                            and not node.attr.startswith("_")
                        ):
                            findings.append(
                                CrossFileFinding(
                                    finding_type="schema_contract_mismatch",
                                    category="bug",
                                    severity="high",
                                    confidence=0.9,
                                    title=f"Unknown attribute '{node.attr}' accessed on {cls_def.name}",
                                    description=(
                                        f"'{caller_mod.file_path}' accesses '{vname}.{node.attr}', "
                                        f"which does not exist on model/schema '{cls_def.name}' defined in '{cls_def.file_path}'."
                                    ),
                                    file_path=caller_mod.file_path,
                                    line=node.lineno,
                                    related_files=[cls_def.file_path],
                                    related_line=cls_def.line,
                                    symbol=f"{cls_def.name}.{node.attr}",
                                    evidence=(
                                        f"Caller: {_extract_snippet(caller_mod.lines, node.lineno, context=0)} | "
                                        f"Defined fields: {sorted(cls_def.fields)[:12]}"
                                    ),
                                    recommendation=(
                                        f"Update attribute access to match '{cls_def.name}' or add '{node.attr}' to '{cls_def.file_path}'."
                                    ),
                                )
                            )

            # Inspect Subscript dict key checks on known dict-returning cross-file functions.
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and isinstance(node.slice, ast.Constant)
                and isinstance(node.slice.value, str)
                and isinstance(node.ctx, ast.Load)
            ):
                vname = node.value.id
                key = node.slice.value
                if vname in var_source_fn:
                    callee_fn, _ = var_source_fn[vname]
                    if (
                        callee_fn.returned_dict_keys is not None
                        and key not in callee_fn.returned_dict_keys
                        and not self._is_dict_get_fallback(node, parent_map)
                    ):
                        findings.append(
                            CrossFileFinding(
                                finding_type="schema_contract_mismatch",
                                category="bug",
                                severity="high",
                                confidence=0.89,
                                title=f"Missing dict key '{key}' expected from '{callee_fn.name}'",
                                description=(
                                    f"'{caller_mod.file_path}' indexes '{vname}[\"{key}\"]', "
                                    f"but '{callee_fn.name}' in '{callee_fn.file_path}' returns keys "
                                    f"{sorted(callee_fn.returned_dict_keys)}."
                                ),
                                file_path=caller_mod.file_path,
                                line=node.lineno,
                                related_files=[callee_fn.file_path],
                                related_line=callee_fn.line,
                                symbol=f"{callee_fn.name}['{key}']",
                                evidence=(
                                    f"Consumer: {_extract_snippet(caller_mod.lines, node.lineno, context=0)} | "
                                    f"Producer keys: {sorted(callee_fn.returned_dict_keys)}"
                                ),
                                recommendation=(
                                    f"Align the response contract between '{callee_fn.file_path}' and '{caller_mod.file_path}', or use `{vname}.get(\"{key}\")`."
                                ),
                            )
                        )

        return findings

    def _resolve_call_target(
        self,
        call_node: ast.Call,
        bindings: dict[str, tuple[str, Any]],
    ) -> tuple[str | None, Any]:
        if isinstance(call_node.func, ast.Name):
            entry = bindings.get(call_node.func.id)
            if entry:
                return entry[0], entry[1]
        elif isinstance(call_node.func, ast.Attribute) and isinstance(
            call_node.func.value, ast.Name
        ):
            base_entry = bindings.get(call_node.func.value.id)
            method_name = call_node.func.attr
            if base_entry:
                kind, target = base_entry
                if kind == "instance" and isinstance(target, _PyClassDef):
                    m_def = target.methods.get(method_name)
                    if m_def:
                        return "func", m_def
                elif kind == "module" and isinstance(target, _ParsedModule):
                    if method_name in target.functions:
                        return "func", target.functions[method_name]
                    if method_name in target.classes:
                        return "class", target.classes[method_name]
        return None, None

    def _check_callable_contract(
        self,
        *,
        caller_mod: _ParsedModule,
        fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
        call_node: ast.Call,
        callee: _PyCallableDef,
        parent_map: dict[int, ast.AST],
        caller_is_async: bool,
        caller_param_names: set[str],
    ) -> list[CrossFileFinding]:
        if callee.file_path == caller_mod.file_path:
            return []

        findings: list[CrossFileFinding] = []
        line = call_node.lineno
        qualified_name = (
            f"{callee.class_name}.{callee.name}" if callee.class_name else callee.name
        )

        # Skip strict arity checks if call uses *args or **kwargs unpacking.
        uses_unpacking = any(isinstance(a, ast.Starred) for a in call_node.args) or any(
            kw.arg is None for kw in call_node.keywords
        )
        if not uses_unpacking:
            pos_count = len(call_node.args)
            kw_names = {kw.arg for kw in call_node.keywords if kw.arg}

            # Unknown keyword arguments
            if not callee.has_kwarg:
                unknown_kws = kw_names - callee.allowed_keyword_params
                if unknown_kws:
                    findings.append(
                        CrossFileFinding(
                            finding_type="signature_mismatch",
                            category="bug",
                            severity="high",
                            confidence=0.95,
                            title=f"Unexpected keyword argument(s) in call to '{qualified_name}'",
                            description=(
                                f"Call passes unknown keyword argument(s) {sorted(unknown_kws)} "
                                f"to '{qualified_name}' defined in '{callee.file_path}'."
                            ),
                            file_path=caller_mod.file_path,
                            line=line,
                            related_files=[callee.file_path],
                            related_line=callee.line,
                            symbol=qualified_name,
                            evidence=_extract_snippet(caller_mod.lines, line),
                            recommendation=(
                                f"Pass valid parameter names ({sorted(callee.allowed_keyword_params)}) or update '{callee.file_path}:{callee.line}'."
                            ),
                        )
                    )

            # Too many positional args
            if callee.max_positional_args is not None and pos_count > callee.max_positional_args:
                findings.append(
                    CrossFileFinding(
                        finding_type="signature_mismatch",
                        category="bug",
                        severity="high",
                        confidence=0.95,
                        title=f"Too many positional arguments in call to '{qualified_name}'",
                        description=(
                            f"Call passes {pos_count} positional arguments, but '{qualified_name}' "
                            f"accepts at most {callee.max_positional_args}."
                        ),
                        file_path=caller_mod.file_path,
                        line=line,
                        related_files=[callee.file_path],
                        related_line=callee.line,
                        symbol=qualified_name,
                        evidence=_extract_snippet(caller_mod.lines, line),
                        recommendation=(
                            f"Match the signature of '{qualified_name}' in '{callee.file_path}:{callee.line}'."
                        ),
                    )
                )

            # Missing required arguments
            call_pos_params = callee.call_positional_params
            supplied_pos = set(call_pos_params[:pos_count]) | (
                kw_names & set(call_pos_params[len(callee.posonly_params) :])
            )
            missing_req = [
                p for p in call_pos_params[: callee.min_positional_args] if p not in supplied_pos
            ]
            for kw_req in callee.required_kwonly:
                if kw_req not in kw_names:
                    missing_req.append(kw_req)
            if missing_req:
                findings.append(
                    CrossFileFinding(
                        finding_type="signature_mismatch",
                        category="bug",
                        severity="high",
                        confidence=0.94,
                        title=f"Missing required argument(s) {missing_req} calling '{qualified_name}'",
                        description=(
                            f"'{caller_mod.file_path}' calls '{qualified_name}' without required argument(s) {missing_req} "
                            f"defined in '{callee.file_path}:{callee.line}'."
                        ),
                        file_path=caller_mod.file_path,
                        line=line,
                        related_files=[callee.file_path],
                        related_line=callee.line,
                        symbol=qualified_name,
                        evidence=_extract_snippet(caller_mod.lines, line),
                        recommendation=(
                            f"Supply {missing_req} in the call or provide default values in '{callee.file_path}'."
                        ),
                    )
                )

        # Missing await on async cross-module call
        if callee.is_async and not self._is_awaited_or_scheduled(call_node, parent_map):
            sev = "high" if caller_is_async else "medium"
            findings.append(
                CrossFileFinding(
                    finding_type="signature_mismatch",
                    category="bug",
                    severity=sev,
                    confidence=0.9,
                    title=f"Missing 'await' on async function '{qualified_name}'",
                    description=(
                        f"'{qualified_name}' in '{callee.file_path}' is an async coroutine, "
                        f"but '{caller_mod.file_path}' calls it without 'await'."
                    ),
                    file_path=caller_mod.file_path,
                    line=line,
                    related_files=[callee.file_path],
                    related_line=callee.line,
                    symbol=qualified_name,
                    evidence=_extract_snippet(caller_mod.lines, line),
                    recommendation=f"Await '{qualified_name}(...)' inside an async caller.",
                )
            )

        # Unhandled domain exception raised in callee without try/except in caller
        if callee.explicit_raises and not self._is_inside_try_block(call_node, parent_map):
            exc_names = sorted({exc for exc, _ in callee.explicit_raises})
            first_raise_line = callee.explicit_raises[0][1]
            # Restrict to likely boundary/API/service calls or custom *Error / ValueError / KeyError
            if any(
                e in ("ValueError", "KeyError", "PermissionError") or e.endswith("Error")
                for e in exc_names
            ):
                findings.append(
                    CrossFileFinding(
                        finding_type="missing_error_handling",
                        category="bug",
                        severity="medium",
                        confidence=0.78,
                        title=f"Uncaught {exc_names[0]} from '{qualified_name}'",
                        description=(
                            f"'{qualified_name}' in '{callee.file_path}' explicitly raises {exc_names}, "
                            f"and '{fn_node.name}' in '{caller_mod.file_path}' calls it without try/except error handling."
                        ),
                        file_path=caller_mod.file_path,
                        line=line,
                        related_files=[callee.file_path],
                        related_line=first_raise_line,
                        symbol=qualified_name,
                        evidence=_extract_snippet(caller_mod.lines, line),
                        recommendation=(
                            f"Wrap the call to '{qualified_name}' in try/except ({', '.join(exc_names)}) and return a structured error."
                        ),
                    )
                )

        # Cross-file security taint propagation (caller param/request input -> sink param)
        if callee.tainted_sink_params:
            bindings_by_param: dict[str, ast.AST] = {}
            call_pos_params = callee.call_positional_params
            for idx, arg_expr in enumerate(call_node.args):
                if idx < len(call_pos_params):
                    bindings_by_param[call_pos_params[idx]] = arg_expr
            for kw in call_node.keywords:
                if kw.arg:
                    bindings_by_param[kw.arg] = kw.value

            for param_name, sinks in callee.tainted_sink_params.items():
                arg_expr = bindings_by_param.get(param_name)
                if arg_expr is None:
                    continue
                arg_names = _expr_references_names(arg_expr)
                is_user_input = bool(arg_names & caller_param_names) or any(
                    hint in arg_names for hint in ("request", "payload", "body", "query", "user_input")
                )
                if is_user_input:
                    sink_title, sink_line, sink_desc = sinks[0]
                    findings.append(
                        CrossFileFinding(
                            finding_type="cross_file_security",
                            category="security",
                            severity="high",
                            confidence=0.87,
                            title=f"Cross-file {sink_title}",
                            description=(
                                f"Input from '{fn_node.name}' in '{caller_mod.file_path}' is passed into "
                                f"'{qualified_name}(..., {param_name}=...)' in '{callee.file_path}', where {sink_desc}."
                            ),
                            file_path=caller_mod.file_path,
                            line=line,
                            related_files=[callee.file_path],
                            related_line=sink_line,
                            symbol=qualified_name,
                            evidence=(
                                f"Origin ({caller_mod.file_path}:{line}): {_extract_snippet(caller_mod.lines, line, context=0)} -> "
                                f"Sink ({callee.file_path}:{sink_line})"
                            ),
                            recommendation=(
                                f"Validate/sanitize '{param_name}' at the boundary and use parameterized queries/safe APIs in '{callee.file_path}'."
                            ),
                        )
                    )

        return findings

    def _check_schema_instantiation(
        self,
        *,
        caller_mod: _ParsedModule,
        call_node: ast.Call,
        cls_def: _PyClassDef,
    ) -> list[CrossFileFinding]:
        if cls_def.file_path == caller_mod.file_path or not cls_def.is_model_or_schema:
            return []
        if not cls_def.fields:
            return []

        uses_unpacking = any(kw.arg is None for kw in call_node.keywords)
        if uses_unpacking:
            return []

        findings: list[CrossFileFinding] = []
        kw_names = {kw.arg for kw in call_node.keywords if kw.arg}
        unknown_fields = kw_names - cls_def.fields
        if unknown_fields:
            findings.append(
                CrossFileFinding(
                    finding_type="schema_contract_mismatch",
                    category="bug",
                    severity="high",
                    confidence=0.9,
                    title=f"Unknown field(s) {sorted(unknown_fields)} constructing '{cls_def.name}'",
                    description=(
                        f"'{caller_mod.file_path}' constructs '{cls_def.name}' with field(s) {sorted(unknown_fields)} "
                        f"not defined in '{cls_def.file_path}'."
                    ),
                    file_path=caller_mod.file_path,
                    line=call_node.lineno,
                    related_files=[cls_def.file_path],
                    related_line=cls_def.line,
                    symbol=cls_def.name,
                    evidence=_extract_snippet(caller_mod.lines, call_node.lineno),
                    recommendation=(
                        f"Use defined '{cls_def.name}' fields ({sorted(cls_def.fields)[:10]}) or update '{cls_def.file_path}'."
                    ),
                )
            )
        return findings

    def _check_settings_attr(
        self,
        caller_mod: _ParsedModule,
        attr_node: ast.Attribute,
        bindings: dict[str, tuple[str, Any]],
    ) -> CrossFileFinding | None:
        if not isinstance(attr_node.value, ast.Name) or not isinstance(
            attr_node.ctx, ast.Load
        ):
            return None
        entry = bindings.get(attr_node.value.id)
        if not entry:
            return None
        kind, cls_def = entry
        if kind != "instance" or not isinstance(cls_def, _PyClassDef) or not cls_def.is_settings:
            return None
        if cls_def.file_path == caller_mod.file_path:
            return None

        attr = attr_node.attr
        if (
            attr in cls_def.fields
            or attr in cls_def.methods
            or attr in _PY_BUILTIN_METHODS
            or attr.startswith("_")
        ):
            return None

        return CrossFileFinding(
            finding_type="config_mismatch",
            category="bug",
            severity="high",
            confidence=0.92,
            title=f"Missing configuration setting '{attr}' on {cls_def.name}",
            description=(
                f"'{caller_mod.file_path}' reads '{attr_node.value.id}.{attr}', "
                f"which is not defined on '{cls_def.name}' in '{cls_def.file_path}'."
            ),
            file_path=caller_mod.file_path,
            line=attr_node.lineno,
            related_files=[cls_def.file_path],
            related_line=cls_def.line,
            symbol=f"{cls_def.name}.{attr}",
            evidence=_extract_snippet(caller_mod.lines, attr_node.lineno),
            recommendation=(
                f"Add '{attr}' with a typed annotation/default to '{cls_def.file_path}' or fix the config attribute name."
            ),
        )

    @staticmethod
    def _build_parent_map(root: ast.AST) -> dict[int, ast.AST]:
        parents: dict[int, ast.AST] = {}
        for parent in ast.walk(root):
            for child in ast.iter_child_nodes(parent):
                parents[id(child)] = parent
        return parents

    @staticmethod
    def _is_awaited_or_scheduled(
        call_node: ast.Call,
        parent_map: dict[int, ast.AST],
    ) -> bool:
        parent = parent_map.get(id(call_node))
        if isinstance(parent, (ast.Await, ast.Return)):
            return True
        if isinstance(parent, ast.Call):
            if isinstance(parent.func, ast.Attribute) and parent.func.attr in (
                "gather",
                "create_task",
                "run",
                "ensure_future",
            ):
                return True
            if isinstance(parent.func, ast.Name) and parent.func.id in (
                "run",
                "create_task",
                "gather",
            ):
                return True
        return False

    @staticmethod
    def _is_inside_try_block(
        node: ast.AST,
        parent_map: dict[int, ast.AST],
    ) -> bool:
        curr: ast.AST | None = node
        while curr is not None:
            parent = parent_map.get(id(curr))
            if isinstance(parent, ast.Try) and curr in parent.body:
                return True
            curr = parent
        return False

    @staticmethod
    def _is_none_check(test: ast.AST, *, expect_not_none: bool) -> bool:
        if isinstance(test, ast.Compare) and any(
            isinstance(c, ast.Constant) and c.value is None for c in test.comparators
        ):
            is_not = any(isinstance(op, ast.IsNot) for op in test.ops)
            is_eq = any(isinstance(op, (ast.Is, ast.Eq)) for op in test.ops)
            return is_not if expect_not_none else is_eq
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return not expect_not_none
        if isinstance(test, ast.Name):
            return expect_not_none
        return False

    @staticmethod
    def _body_exits(stmts: list[ast.stmt]) -> bool:
        return any(isinstance(s, (ast.Return, ast.Raise)) for s in stmts)

    @staticmethod
    def _is_attribute_guarded_by_parent(
        attr_node: ast.Attribute,
        var_name: str,
        parent_map: dict[int, ast.AST],
    ) -> bool:
        curr: ast.AST | None = attr_node
        while curr is not None:
            parent = parent_map.get(id(curr))
            if isinstance(parent, ast.IfExp) and curr is parent.body or isinstance(parent, ast.If) and curr is not parent.test:
                if var_name in _expr_references_names(parent.test):
                    return True
            elif (
                isinstance(parent, ast.BoolOp)
                and isinstance(parent.op, ast.And)
                and any(
                    var_name in _expr_references_names(val)
                    for val in parent.values
                    if val is not curr
                )
            ):
                return True
            curr = parent
        return False

    @staticmethod
    def _is_dict_get_fallback(
        sub_node: ast.Subscript,
        parent_map: dict[int, ast.AST],
    ) -> bool:
        curr: ast.AST | None = sub_node
        while curr is not None:
            parent = parent_map.get(id(curr))
            if isinstance(parent, ast.Try) and curr in parent.body:
                return True
            curr = parent
        return False


    def analyze_repository(
        self,
        *,
        ctx: RepositoryContext,
        files: list[dict[str, Any]],
        focus_files: list[str] | None = None,
    ) -> CrossFileAnalysisResult:
        """Run cross-file AST defect checks together with codebase-aware recommendations."""
        from app.services.codebase_recommendation_service import (
            codebase_recommendation_service,
        )

        cross_findings = self.analyze(
            ctx=ctx,
            files=files,
            focus_files=focus_files,
        )
        conventions, recommendations = codebase_recommendation_service.analyze_recommendations(
            ctx=ctx,
            files=files,
            focus_files=focus_files,
        )
        edge_count = sum(len(targets) for targets in ctx.dependency_graph.edges.values())
        return CrossFileAnalysisResult(
            cross_file_findings=cross_findings,
            conventions=conventions,
            codebase_recommendations=recommendations,
            analyzed_relationships=edge_count,
        )


cross_file_analyzer = CrossFileAnalyzer()
