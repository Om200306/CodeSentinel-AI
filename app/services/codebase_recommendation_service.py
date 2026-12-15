import ast
import re
from pathlib import PurePosixPath
from typing import Any

from app.schemas.cross_file import CodebaseConventions, CodebaseRecommendation
from app.schemas.repository_context import FileAnalysisSummary, RepositoryContext

_IDENT_SPLIT_RE = re.compile(r"[_\-]+|(?<!^)(?=[A-Z])")


def _normalize_symbol_tokens(name: str) -> list[str]:
    parts: list[str] = []
    for raw in _IDENT_SPLIT_RE.split(name):
        token = raw.strip().lower()
        if token and token not in ("py", "ts", "js", "helper", "util"):
            parts.append(token)
    return parts


def _is_test_path(path: str) -> bool:
    lower = path.lower()
    parts = PurePosixPath(lower).parts
    name = PurePosixPath(lower).name
    return "tests" in parts or name.startswith("test_") or name.endswith("_test.py")


class CodebaseRecommendationService:
    """Extracts repository conventions and generates codebase-aware recommendations."""

    def extract_conventions(
        self,
        ctx: RepositoryContext,
        files: list[dict[str, Any]] | None = None,
    ) -> CodebaseConventions:
        """Identify architectural pattern, naming conventions, and reusable utilities."""
        components = ctx.components
        has_routes = bool(components.get("api_routes"))
        has_services = bool(components.get("services"))
        has_models = bool(components.get("models"))
        has_schemas = bool(components.get("schemas"))
        has_ui = bool(components.get("ui_components"))

        if has_routes and has_services and (has_models or has_schemas):
            arch = (
                "Full-Stack Layered Architecture (Frontend + FastAPI routes -> services -> schemas/models)"
                if has_ui
                else "Layered Backend Architecture (api_routes -> services -> schemas/models)"
            )
        elif has_services and has_routes:
            arch = "Service-Oriented API Architecture (routes -> services)"
        elif has_ui:
            arch = "Component-Based Frontend + API Architecture"
        else:
            arch = "Modular Multi-File Repository"

        service_paths = components.get("services", [])
        service_suffix_ratio = (
            sum(1 for p in service_paths if p.endswith("_service.py")) / len(service_paths)
            if service_paths
            else 0.0
        )

        naming_conventions: dict[str, str] = {}
        if service_suffix_ratio >= 0.5:
            naming_conventions["services"] = "*_service.py modules with <Name>Service classes"
        elif service_paths:
            naming_conventions["services"] = "Service classes/modules under services/"

        if has_schemas:
            naming_conventions["schemas"] = "Pydantic BaseModel schemas in schemas/"
        if has_models:
            naming_conventions["models"] = "SQLAlchemy 2.x Mapped models inheriting Base"
        if has_routes:
            naming_conventions["api_routes"] = "FastAPI APIRouter modules delegating to services"

        file_text_map = {
            f["file_path"]: f["content"]
            for f in (files or [])
            if f.get("file_path") and isinstance(f.get("content"), str)
        }

        reusable_components: list[dict[str, Any]] = []
        shared_utilities: list[str] = []
        service_singletons: list[str] = []

        for path, summary in sorted(ctx.files.items()):
            if _is_test_path(path) or path.endswith("__init__.py"):
                continue

            for fn in summary.functions:
                if fn.name.startswith("_") or fn.is_method:
                    continue
                item = {
                    "symbol": fn.name,
                    "kind": "function",
                    "file_path": path,
                    "start_line": fn.start_line,
                    "parameters": fn.parameters,
                    "role": summary.role,
                }
                reusable_components.append(item)
                if summary.role in ("service", "module", "agent", "task"):
                    shared_utilities.append(f"{path}:{fn.name}")

            for cls in summary.classes:
                if cls.name.startswith("_"):
                    continue
                if summary.role in ("service", "schema", "model"):
                    reusable_components.append(
                        {
                            "symbol": cls.name,
                            "kind": f"{summary.role}_class",
                            "file_path": path,
                            "start_line": cls.start_line,
                            "methods": cls.methods[:12],
                            "role": summary.role,
                        }
                    )

            # Inspect module-level singletons like `foo_service = FooService()`.
            content = file_text_map.get(path)
            if content and path.endswith(".py") and summary.role == "service":
                try:
                    tree = ast.parse(content)
                    for stmt in tree.body:
                        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
                            for tgt in stmt.targets:
                                if isinstance(tgt, ast.Name) and tgt.id.endswith("_service"):
                                    service_singletons.append(f"{path}:{tgt.id}")
                except SyntaxError:
                    pass

        return CodebaseConventions(
            architectural_pattern=arch,
            naming_conventions=naming_conventions,
            reusable_components=reusable_components[:60],
            shared_utilities=shared_utilities[:40],
            service_singletons=sorted(set(service_singletons)),
        )

    def analyze_recommendations(
        self,
        *,
        ctx: RepositoryContext,
        files: list[dict[str, Any]],
        focus_files: list[str] | None = None,
    ) -> tuple[CodebaseConventions, list[CodebaseRecommendation]]:
        """Generate convention, reuse, and architecture recommendations grounded in ctx."""
        conventions = self.extract_conventions(ctx, files=files)
        file_text_map = {
            f["file_path"]: f["content"]
            for f in files
            if f.get("file_path") and isinstance(f.get("content"), str)
        }

        targets = (
            [p for p in focus_files if p in ctx.files and not _is_test_path(p)]
            if focus_files
            else [p for p in sorted(ctx.files.keys()) if not _is_test_path(p)]
        )

        # Build catalog of existing non-private top-level helpers across repository.
        existing_helpers: list[tuple[str, str, int, list[str]]] = []
        for path, summary in sorted(ctx.files.items()):
            if _is_test_path(path) or path.endswith("__init__.py"):
                continue
            for fn in summary.functions:
                if fn.name.startswith("_") or fn.is_method:
                    continue
                if len(fn.name) < 5:
                    continue
                tokens = _normalize_symbol_tokens(fn.name)
                existing_helpers.append((path, fn.name, fn.start_line, tokens))

        has_config_file = any(
            PurePosixPath(p).name in ("config.py", "settings.py")
            for p in ctx.files
        )
        has_services_layer = bool(ctx.components.get("services"))
        model_paths = ctx.components.get("models", [])
        repo_uses_sqlalchemy_base = any(
            any("Base" in cls.bases for cls in ctx.files[p].classes)
            for p in model_paths
            if p in ctx.files
        )

        recommendations: list[CodebaseRecommendation] = []
        seen: set[tuple[str, str, str]] = set()

        for path in targets:
            summary: FileAnalysisSummary = ctx.files[path]
            content = file_text_map.get(path, "")

            # 1. Avoid duplicating existing helpers/functions already present in codebase.
            for fn in summary.functions:
                if fn.name.startswith("_") or fn.is_method or len(fn.name) < 6:
                    continue
                fn_tokens = set(_normalize_symbol_tokens(fn.name))
                for other_path, other_name, other_line, other_tokens in existing_helpers:
                    if other_path == path:
                        continue
                    other_set = set(other_tokens)
                    exact_match = fn.name == other_name
                    overlap = (
                        len(fn_tokens & other_set) / len(fn_tokens | other_set)
                        if (fn_tokens and other_set and len(fn_tokens) >= 2)
                        else 0.0
                    )
                    if exact_match or overlap >= 0.75:
                        key = ("reuse_existing", path, f"{fn.name}->{other_path}:{other_name}")
                        if key in seen:
                            continue
                        seen.add(key)
                        recommendations.append(
                            CodebaseRecommendation(
                                title=f"Reuse existing helper '{other_name}' instead of redefining '{fn.name}'",
                                category="reuse_existing",
                                file_path=path,
                                affected_files=[path, other_path],
                                existing_components=[f"{other_path}:{other_name} (line {other_line})"],
                                rationale=(
                                    f"The codebase already implements '{other_name}' in '{other_path}', "
                                    "so reusing it prevents duplicated business logic and drift."
                                ),
                                evidence=(
                                    f"New symbol '{fn.name}' in '{path}:{fn.start_line}' matches existing "
                                    f"'{other_name}' in '{other_path}:{other_line}'."
                                ),
                                recommendation=(
                                    f"Import and reuse '{other_name}' from '{other_path}' instead of duplicating it in '{path}'."
                                ),
                            )
                        )

            # 2. Architectural boundary check: routes accessing ORM/DB or os.environ directly.
            if summary.role == "api_route" and has_services_layer and content:
                direct_db_imports = [
                    imp
                    for imp in summary.imports
                    if "sqlalchemy" in imp.module.lower()
                    and not any(n in ("Session",) for n in imp.imported_names)
                ]
                if direct_db_imports or ".query(" in content:
                    key = ("architecture_alignment", path, "route_direct_db")
                    if key not in seen:
                        seen.add(key)
                        example_svc = ctx.components["services"][0]
                        recommendations.append(
                            CodebaseRecommendation(
                                title="Delegate database queries from route handler to a service module",
                                category="architecture_alignment",
                                file_path=path,
                                affected_files=[path, example_svc],
                                existing_components=ctx.components["services"][:3],
                                rationale=(
                                    f"This repository follows '{conventions.architectural_pattern}' where API routes stay thin "
                                    "and database logic lives inside service modules."
                                ),
                                evidence=(
                                    f"Route module '{path}' references SQLAlchemy query logic directly instead of calling a service."
                                ),
                                recommendation=(
                                    f"Move query operations into a service class (similar to '{example_svc}') and inject/call it from '{path}'."
                                ),
                            )
                        )

            if has_config_file and summary.role != "config" and (
                "os.environ" in content or "os.getenv(" in content
            ):
                cfg_file = next(
                    p
                    for p in ctx.files
                    if PurePosixPath(p).name in ("config.py", "settings.py")
                )
                key = ("architecture_alignment", path, "direct_env_lookup")
                if key not in seen:
                    seen.add(key)
                    recommendations.append(
                        CodebaseRecommendation(
                            title="Use centralized Settings instead of direct os.getenv/os.environ access",
                            category="architecture_alignment",
                            file_path=path,
                            affected_files=[path, cfg_file],
                            existing_components=[cfg_file],
                            rationale=(
                                f"Project configuration is centralized in '{cfg_file}' using typed Settings, "
                                "ensuring validation and consistent defaults across modules and Celery workers."
                            ),
                            evidence=f"'{path}' accesses os.getenv/os.environ directly.",
                            recommendation=f"Declare the configuration setting on Settings in '{cfg_file}' and import `settings`.",
                        )
                    )

            # 3. Pattern & naming consistency checks.
            if (
                summary.role == "service"
                and not summary.classes
                and conventions.service_singletons
                and not path.endswith(("__init__.py", "token_budget.py"))
            ):
                key = ("naming_convention", path, "service_class_pattern")
                if key not in seen:
                    seen.add(key)
                    recommendations.append(
                        CodebaseRecommendation(
                            title="Follow repository *Service class convention for new service module",
                            category="naming_convention",
                            file_path=path,
                            affected_files=[path],
                            existing_components=conventions.service_singletons[:3],
                            rationale=(
                                "Existing service modules encapsulate behavior inside a `<Name>Service` class "
                                "and export a module-level singleton instance."
                            ),
                            evidence=(
                                f"'{path}' defines standalone functions with no service class, unlike existing singletons "
                                f"{conventions.service_singletons[:2]}."
                            ),
                            recommendation=(
                                "Wrap related operations in a `<Domain>Service` class and expose a singleton instance if appropriate."
                            ),
                        )
                    )

            if (
                summary.role == "model"
                and repo_uses_sqlalchemy_base
                and summary.classes
                and not any("Base" in c.bases for c in summary.classes)
            ):
                key = ("pattern_consistency", path, "orm_base_class")
                if key not in seen:
                    seen.add(key)
                    recommendations.append(
                        CodebaseRecommendation(
                            title="Inherit SQLAlchemy declarative `Base` in new model class",
                            category="pattern_consistency",
                            file_path=path,
                            affected_files=[path, *model_paths[:2]],
                            existing_components=model_paths[:3],
                            rationale=(
                                "All repository ORM models inherit `Base` (`app.database.base.Base`) so Alembic autogenerate "
                                "and metadata inspection track them automatically."
                            ),
                            evidence=f"Model class(es) in '{path}' do not list `Base` in base classes.",
                            recommendation="Inherit `Base` and use SQLAlchemy 2.x `Mapped` / `mapped_column` typing.",
                        )
                    )

        return conventions, recommendations


codebase_recommendation_service = CodebaseRecommendationService()
