import json
from collections import Counter, deque
from pathlib import PurePosixPath

from app.schemas.repository_context import (
    DependencyGraph,
    FileAnalysisSummary,
    RepositoryContext,
)
from app.services.code_parser_service import code_parser_service
from app.services.github_service import github_services

_FRAMEWORK_HINTS: dict[str, str] = {
    "fastapi": "FastAPI",
    "sqlalchemy": "SQLAlchemy",
    "alembic": "Alembic",
    "langgraph": "LangGraph",
    "langchain": "LangChain",
    "celery": "Celery",
    "redis": "Redis",
    "pydantic": "Pydantic",
    "pytest": "Pytest",
    "django": "Django",
    "flask": "Flask",
    "react": "React",
    "react-router-dom": "React Router",
    "vite": "Vite",
    "tailwindcss": "Tailwind CSS",
    "axios": "Axios",
    "recharts": "Recharts",
    "express": "Express",
    "next": "Next.js",
}


class RepositoryContextService:
    """Builds repository structure, dependency graph, and compact AI context."""

    def build_context_from_github(
        self,
        owner: str,
        repo_name: str,
        branch: str = "main",
        max_files: int = 250,
    ) -> RepositoryContext:
        """Fetch a repository snapshot via GitHubServices and analyze its structure."""
        snapshot = github_services.get_repository_snapshot(
            owner=owner,
            repo_name=repo_name,
            branch_name=branch,
            max_files=max_files,
        )
        return self.build_context_from_files(
            repository=snapshot["full_name"],
            branch=snapshot["branch"],
            commit_sha=snapshot["commit_sha"],
            files=snapshot["files"],
            manifests=snapshot.get("manifests", []),
        )

    def build_context_from_files(
        self,
        *,
        repository: str,
        branch: str,
        commit_sha: str,
        files: list[dict],
        manifests: list[dict] | None = None,
    ) -> RepositoryContext:
        """Build a structured RepositoryContext from source and manifest files."""
        known_files = {
            f["file_path"] for f in files if f.get("file_path")
        }

        parsed_files: dict[str, FileAnalysisSummary] = {}
        language_counts: Counter[str] = Counter()
        edges: dict[str, list[str]] = {}
        reverse_edges: dict[str, list[str]] = {}
        external_deps: set[str] = set()
        dir_counts: Counter[str] = Counter()

        for f in files:
            file_path = f.get("file_path", "")
            content = f.get("content", "")
            language = f.get("language", "Unknown")
            if not file_path or not isinstance(content, str):
                continue

            summary = code_parser_service.parse_file(
                file_path=file_path,
                language=language,
                content=content,
                known_files=known_files,
            )
            parsed_files[file_path] = summary
            language_counts[summary.language] += 1

            parts = PurePosixPath(file_path).parts
            if len(parts) > 1:
                dir_counts[parts[0]] += 1
            if len(parts) > 2:
                dir_counts["/".join(parts[:2])] += 1

            file_edges: list[str] = []
            for imp in summary.imports:
                if imp.resolved_file:
                    if imp.resolved_file not in file_edges:
                        file_edges.append(imp.resolved_file)
                    reverse_edges.setdefault(imp.resolved_file, [])
                    if file_path not in reverse_edges[imp.resolved_file]:
                        reverse_edges[imp.resolved_file].append(file_path)
                elif not imp.is_relative:
                    root_pkg = imp.module.split(".")[0].split("/")[0]
                    if root_pkg:
                        external_deps.add(root_pkg)

            edges[file_path] = sorted(file_edges)
            reverse_edges.setdefault(file_path, [])

        for key, importers in reverse_edges.items():
            reverse_edges[key] = sorted(importers)

        frameworks = self._detect_frameworks(
            external_deps=external_deps,
            manifests=manifests or [],
        )
        components = self._group_components(parsed_files)
        entry_points = sorted(components.get("entrypoints", []))
        key_directories = [d for d, _count in dir_counts.most_common(12)]

        ctx = RepositoryContext(
            repository=repository,
            branch=branch,
            commit_sha=commit_sha,
            languages=dict(language_counts),
            frameworks=frameworks,
            key_directories=key_directories,
            entry_points=entry_points,
            components=components,
            files=parsed_files,
            dependency_graph=DependencyGraph(
                edges=edges,
                reverse_edges=reverse_edges,
                external_dependencies=sorted(external_deps),
            ),
        )
        ctx.architecture_summary = self.build_architecture_summary(ctx)
        return ctx

    def build_architecture_summary(self, ctx: RepositoryContext) -> str:
        """Generate a concise repository architecture summary for users and AI agents."""
        langs = ", ".join(
            f"{lang} ({cnt})" for lang, cnt in sorted(ctx.languages.items())
        ) or "Unknown"
        fws = ", ".join(ctx.frameworks) or "None detected"
        entries = ", ".join(ctx.entry_points[:6]) or "None identified"
        dirs = ", ".join(ctx.key_directories[:8]) or "root"

        central_modules = sorted(
            ctx.dependency_graph.reverse_edges.items(),
            key=lambda kv: len(kv[1]),
            reverse=True,
        )
        hubs = [
            f"{path} ({len(importers)} dependents)"
            for path, importers in central_modules[:6]
            if importers
        ]

        lines = [
            f"Repository: {ctx.repository} (branch: {ctx.branch}, commit: {ctx.commit_sha[:7]})",
            f"Total analyzed source files: {len(ctx.files)}",
            f"Languages: {langs}",
            f"Detected frameworks & libraries: {fws}",
            f"Key directories: {dirs}",
            f"Entry points: {entries}",
        ]
        if hubs:
            lines.append(f"Core shared modules: {', '.join(hubs)}")
        for role_name, label in (
            ("api_routes", "API routes"),
            ("services", "Services"),
            ("models", "Database models"),
            ("agents", "AI agents"),
            ("tasks", "Background tasks"),
            ("ui_components", "Frontend UI"),
        ):
            items = ctx.components.get(role_name, [])
            if items:
                preview = ", ".join(items[:8])
                suffix = f" (+{len(items) - 8} more)" if len(items) > 8 else ""
                lines.append(f"{label}: {preview}{suffix}")

        return "\n".join(lines)

    def get_compact_prompt_context(
        self,
        ctx: RepositoryContext,
        focus_files: list[str] | None = None,
        max_chars: int = 4000,
    ) -> str:
        """Return a bounded architecture + dependency context snippet safe for LLM prompts."""
        sections = [ctx.architecture_summary]

        if focus_files:
            related = self.get_related_files(ctx, focus_files, depth=1, max_files=10)
            dep_lines = []
            for fp in focus_files[:10]:
                imports = ctx.dependency_graph.edges.get(fp, [])
                importers = ctx.dependency_graph.reverse_edges.get(fp, [])
                if imports or importers:
                    dep_lines.append(
                        f"- {fp}: imports={imports[:5]} | imported_by={importers[:5]}"
                    )
            if dep_lines:
                sections.append("Target file dependencies:\n" + "\n".join(dep_lines))
            if related:
                sections.append(
                    "Related modules in repository: " + ", ".join(related[:10])
                )

        combined = "\n\n".join(sections)
        if len(combined) > max_chars:
            return combined[: max_chars - 3] + "..."
        return combined

    def get_related_files(
        self,
        ctx: RepositoryContext,
        file_paths: list[str],
        depth: int = 1,
        max_files: int = 12,
    ) -> list[str]:
        """Traverse dependency edges and reverse edges up to depth hops."""
        seed = set(file_paths)
        visited = set(file_paths)
        queue: deque[tuple[str, int]] = deque((fp, 0) for fp in file_paths)
        related: list[str] = []

        while queue and len(related) < max_files:
            current, current_depth = queue.popleft()
            if current_depth >= depth:
                continue

            neighbors = (
                ctx.dependency_graph.edges.get(current, [])
                + ctx.dependency_graph.reverse_edges.get(current, [])
            )
            for neighbor in neighbors:
                if neighbor in visited:
                    continue
                visited.add(neighbor)
                if neighbor not in seed:
                    related.append(neighbor)
                    if len(related) >= max_files:
                        break
                queue.append((neighbor, current_depth + 1))

        return related

    def find_symbol_definitions(
        self,
        ctx: RepositoryContext,
        symbol_name: str,
    ) -> list[dict]:
        """Find function or class definitions matching symbol_name."""
        target = symbol_name.strip().lower()
        matches: list[dict] = []
        for summary in ctx.files.values():
            for fn in summary.functions:
                if fn.name.lower() == target or target in fn.name.lower():
                    matches.append({
                        "kind": "method" if fn.is_method else "function",
                        "name": fn.name,
                        "class_name": fn.class_name,
                        "file_path": fn.file_path,
                        "start_line": fn.start_line,
                        "end_line": fn.end_line,
                        "parameters": fn.parameters,
                        "return_annotation": fn.return_annotation,
                    })
            for cls in summary.classes:
                if cls.name.lower() == target or target in cls.name.lower():
                    matches.append({
                        "kind": "class",
                        "name": cls.name,
                        "file_path": cls.file_path,
                        "start_line": cls.start_line,
                        "end_line": cls.end_line,
                        "bases": cls.bases,
                        "methods": cls.methods,
                    })
        return matches

    def find_symbol_references(
        self,
        ctx: RepositoryContext,
        symbol_name: str,
    ) -> list[dict]:
        """Find files and functions referencing or importing symbol_name."""
        target = symbol_name.strip()
        refs: list[dict] = []
        for summary in ctx.files.values():
            for imp in summary.imports:
                if target in imp.imported_names or target == imp.module.split(".")[-1]:
                    refs.append({
                        "kind": "import",
                        "file_path": summary.file_path,
                        "line": imp.line,
                        "module": imp.module,
                    })
            for fn in summary.functions:
                if target in fn.calls:
                    refs.append({
                        "kind": "call",
                        "file_path": summary.file_path,
                        "caller": (
                            f"{fn.class_name}.{fn.name}" if fn.class_name else fn.name
                        ),
                        "start_line": fn.start_line,
                        "end_line": fn.end_line,
                    })
        return refs

    @staticmethod
    def _detect_frameworks(
        external_deps: set[str],
        manifests: list[dict],
    ) -> list[str]:
        detected: set[str] = set()

        for pkg in external_deps:
            normalized = pkg.lower().replace("_", "-")
            if normalized in _FRAMEWORK_HINTS:
                detected.add(_FRAMEWORK_HINTS[normalized])

        for manifest in manifests:
            path_lower = manifest.get("file_path", "").lower()
            content = manifest.get("content", "")
            content_lower = content.lower()

            if path_lower.endswith("package.json"):
                try:
                    pkg_json = json.loads(content)
                    deps = {
                        *pkg_json.get("dependencies", {}).keys(),
                        *pkg_json.get("devDependencies", {}).keys(),
                    }
                    for dep in deps:
                        if dep.lower() in _FRAMEWORK_HINTS:
                            detected.add(_FRAMEWORK_HINTS[dep.lower()])
                except json.JSONDecodeError:
                    pass
            else:
                for key, label in _FRAMEWORK_HINTS.items():
                    if key in content_lower:
                        detected.add(label)

        return sorted(detected)

    @staticmethod
    def _group_components(
        parsed_files: dict[str, FileAnalysisSummary],
    ) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {
            "entrypoints": [],
            "api_routes": [],
            "services": [],
            "models": [],
            "schemas": [],
            "agents": [],
            "tasks": [],
            "ui_components": [],
            "tests": [],
            "configs": [],
        }
        role_map = {
            "entrypoint": "entrypoints",
            "api_route": "api_routes",
            "service": "services",
            "model": "models",
            "schema": "schemas",
            "agent": "agents",
            "task": "tasks",
            "ui_component": "ui_components",
            "test": "tests",
            "config": "configs",
        }
        for path, summary in sorted(parsed_files.items()):
            bucket = role_map.get(summary.role)
            if bucket:
                grouped[bucket].append(path)
        return {k: v for k, v in grouped.items() if v}


repository_context_service = RepositoryContextService()
