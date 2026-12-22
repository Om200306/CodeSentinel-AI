import fnmatch
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.security import redact_secrets
from app.models import Finding, PullRequest, Repository, Review
from app.schemas.agent_tools import (
    FindSymbolReferencesInput,
    GetPreviousReviewFindingsInput,
    GetRepositoryArchitectureInput,
    InspectFileDependenciesInput,
    ReadRepositoryFileInput,
    RetrieveCodeChunksInput,
    SearchClassDefinitionsInput,
    SearchFunctionDefinitionsInput,
    SearchRepositoryFilesInput,
    ToolCallRecord,
    validate_safe_repo_path,
)
from app.schemas.repository_context import RepositoryContext
from app.services.authorization_service import authorization_service
from app.services.rag_service import RAGService, rag_service
from app.services.repository_context_service import repository_context_service


class RepositoryToolToolkit:
    """Repository-scoped, read-only, budget- and output-limited toolset for AI agents."""

    def __init__(
        self,
        *,
        ctx: RepositoryContext,
        files: list[dict[str, Any]],
        previous_findings: list[dict[str, Any]] | None = None,
        db: Session | None = None,
        rag: RAGService | None = None,
        organization_id: int | None = None,
        repository_id: int | None = None,
        user_id: int | None = None,
        max_tool_calls: int = 20,
        max_output_chars: int = 6000,
        max_read_lines: int = 200,
        max_file_bytes: int = 256_000,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.ctx = ctx
        self.repository_name = ctx.repository
        self.organization_id = organization_id
        self.repository_id = repository_id
        self.user_id = user_id
        self.commit_sha = ctx.commit_sha
        self.db = db
        self.rag = rag or rag_service
        self.max_tool_calls = max_tool_calls
        self.max_output_chars = max_output_chars
        self.max_read_lines = max_read_lines
        self.max_file_bytes = max_file_bytes
        self.timeout_seconds = timeout_seconds
        self.call_history: list[ToolCallRecord] = []

        # Index only safe, validated paths belonging to this repository snapshot.
        self._files: dict[str, dict[str, Any]] = {}
        for item in files:
            raw_path = item.get("file_path")
            content = item.get("content")
            if not raw_path or not isinstance(content, str):
                continue
            try:
                safe_path = validate_safe_repo_path(raw_path)
            except ValueError:
                continue
            self._files[safe_path] = {
                "file_path": safe_path,
                "language": item.get("language", "Unknown"),
                "content": content,
            }

        self._previous_findings = list(previous_findings or [])
        self._registry: dict[
            str,
            tuple[type[BaseModel], Callable[[Any], Any], str],
        ] = {
            "search_repository_files": (
                SearchRepositoryFilesInput,
                self._search_repository_files,
                "List or filter file paths in the current repository snapshot.",
            ),
            "read_repository_file": (
                ReadRepositoryFileInput,
                self._read_repository_file,
                "Read a bounded line range from a file in the current repository.",
            ),
            "search_function_definitions": (
                SearchFunctionDefinitionsInput,
                self._search_function_definitions,
                "Search function and method definitions across the repository.",
            ),
            "search_class_definitions": (
                SearchClassDefinitionsInput,
                self._search_class_definitions,
                "Search class definitions across the repository.",
            ),
            "find_symbol_references": (
                FindSymbolReferencesInput,
                self._find_symbol_references,
                "Find files and callers referencing or importing a symbol name.",
            ),
            "inspect_file_dependencies": (
                InspectFileDependenciesInput,
                self._inspect_file_dependencies,
                "Inspect imports, reverse dependents, and related files for a file.",
            ),
            "retrieve_code_chunks": (
                RetrieveCodeChunksInput,
                self._retrieve_code_chunks,
                "Retrieve semantically related code chunks scoped to this repo and commit.",
            ),
            "get_previous_review_findings": (
                GetPreviousReviewFindingsInput,
                self._get_previous_review_findings,
                "Retrieve previous review findings recorded for this repository.",
            ),
            "get_repository_architecture": (
                GetRepositoryArchitectureInput,
                self._get_repository_architecture,
                "Inspect languages, frameworks, components, entry points, and architecture summary.",
            ),
        }

    @property
    def calls_used(self) -> int:
        return len(self.call_history)

    def execute_tool(
        self,
        tool_name: str,
        raw_args: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate arguments, enforce security/budget/timeout, and execute read-only tool."""
        started = time.monotonic()
        args_dict = raw_args if isinstance(raw_args, dict) else {}

        if tool_name not in self._registry:
            return self._record_error(
                tool_name=tool_name,
                args=args_dict,
                started=started,
                error=f"Unknown tool '{tool_name}'",
            )

        if len(self.call_history) >= self.max_tool_calls:
            return self._record_error(
                tool_name=tool_name,
                args=args_dict,
                started=started,
                error=f"Tool call limit ({self.max_tool_calls}) exceeded",
            )

        schema_cls, handler, _desc = self._registry[tool_name]
        try:
            validated = schema_cls.model_validate(args_dict)
        except ValidationError as exc:
            return self._record_error(
                tool_name=tool_name,
                args=args_dict,
                started=started,
                error=f"Invalid tool arguments: {exc.errors()[0].get('msg', str(exc))}",
            )
        except ValueError as exc:
            return self._record_error(
                tool_name=tool_name,
                args=args_dict,
                started=started,
                error=f"Invalid tool arguments: {exc}",
            )

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(handler, validated)
                raw_result = future.result(timeout=self.timeout_seconds)
        except FuturesTimeoutError:
            return self._record_error(
                tool_name=tool_name,
                args=validated.model_dump(),
                started=started,
                error=f"Tool '{tool_name}' timed out after {self.timeout_seconds}s",
            )
        except (FileNotFoundError, ValueError, RuntimeError, LookupError, SQLAlchemyError) as exc:
            return self._record_error(
                tool_name=tool_name,
                args=validated.model_dump(),
                started=started,
                error=f"Tool '{tool_name}' failed: {exc}",
            )

        payload, truncated = self._sanitize_and_bound(raw_result)
        elapsed_ms = round((time.monotonic() - started) * 1000, 2)
        self.call_history.append(
            ToolCallRecord(
                tool_name=tool_name,
                arguments=validated.model_dump(),
                ok=True,
                duration_ms=elapsed_ms,
                truncated=truncated,
            )
        )
        return {
            "ok": True,
            "tool": tool_name,
            "repository": self.repository_name,
            "commit_sha": self.commit_sha,
            "truncated": truncated,
            "data": payload,
        }

    def as_langchain_tools(self) -> list[BaseTool]:
        """Expose all scoped read-only tools as schema-validated LangChain StructuredTools."""
        tools: list[BaseTool] = []
        for tool_name, (schema_cls, _handler, desc) in self._registry.items():

            def _make_runner(name: str) -> Callable[..., dict[str, Any]]:
                def _runner(**kwargs: Any) -> dict[str, Any]:
                    return self.execute_tool(name, kwargs)

                return _runner

            tools.append(
                StructuredTool.from_function(
                    func=_make_runner(tool_name),
                    name=tool_name,
                    description=desc,
                    args_schema=schema_cls,
                )
            )
        return tools

    def _record_error(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        started: float,
        error: str,
    ) -> dict[str, Any]:
        elapsed_ms = round((time.monotonic() - started) * 1000, 2)
        self.call_history.append(
            ToolCallRecord(
                tool_name=tool_name,
                arguments=args,
                ok=False,
                duration_ms=elapsed_ms,
                error=error,
            )
        )
        return {
            "ok": False,
            "tool": tool_name,
            "error": error,
        }

    def _sanitize_and_bound(self, value: Any) -> tuple[Any, bool]:
        """Recursively redact secrets and enforce max_output_chars cap."""
        cleaned = self._redact_recursive(value)
        serialized = json.dumps(cleaned, default=str)
        if len(serialized) <= self.max_output_chars:
            return cleaned, False

        if isinstance(cleaned, dict) and "content" in cleaned and isinstance(
            cleaned["content"], str
        ):
            budget = max(200, self.max_output_chars - 300)
            bounded = dict(cleaned)
            bounded["content"] = cleaned["content"][:budget] + "\n...[truncated]"
            return bounded, True

        if isinstance(cleaned, list):
            trimmed: list[Any] = []
            running = 2
            for item in cleaned:
                item_len = len(json.dumps(item, default=str)) + 2
                if running + item_len > self.max_output_chars and trimmed:
                    break
                trimmed.append(item)
                running += item_len
            return trimmed, True

        return serialized[: self.max_output_chars] + "...[truncated]", True

    @classmethod
    def _redact_recursive(cls, value: Any) -> Any:
        if isinstance(value, str):
            return redact_secrets(value)
        if isinstance(value, list):
            return [cls._redact_recursive(v) for v in value]
        if isinstance(value, dict):
            return {k: cls._redact_recursive(v) for k, v in value.items()}
        return value

    # ------------------------------------------------------------------
    # Read-only tool handlers
    # ------------------------------------------------------------------

    def _search_repository_files(
        self,
        params: SearchRepositoryFilesInput,
    ) -> list[dict[str, Any]]:
        all_paths = sorted(set(self._files.keys()) | set(self.ctx.files.keys()))
        pat = params.pattern.lower()
        results: list[dict[str, Any]] = []
        for path in all_paths:
            if pat:
                is_glob = any(ch in pat for ch in ("*", "?"))
                matched = (
                    fnmatch.fnmatch(path.lower(), pat)
                    if is_glob
                    else pat in path.lower()
                )
                if not matched:
                    continue
            summary = self.ctx.files.get(path)
            results.append(
                {
                    "file_path": path,
                    "language": summary.language if summary else "Unknown",
                    "role": summary.role if summary else "module",
                    "line_count": summary.line_count if summary else None,
                }
            )
            if len(results) >= params.limit:
                break
        return results

    def _read_repository_file(
        self,
        params: ReadRepositoryFileInput,
    ) -> dict[str, Any]:
        entry = self._files.get(params.file_path)
        if not entry:
            raise FileNotFoundError(
                f"File '{params.file_path}' is not in repository '{self.repository_name}'"
            )

        raw_content: str = entry["content"]
        if len(raw_content.encode("utf-8", errors="ignore")) > self.max_file_bytes:
            raise ValueError(
                f"File '{params.file_path}' exceeds maximum readable size ({self.max_file_bytes} bytes)"
            )

        lines = raw_content.splitlines()
        total_lines = len(lines)
        start = min(params.start_line, max(1, total_lines)) if total_lines else 1
        requested_end = params.end_line or (start + self.max_read_lines - 1)
        capped_end = min(
            requested_end,
            start + self.max_read_lines - 1,
            total_lines,
        )
        truncated_lines = bool(
            total_lines > capped_end and (params.end_line is None or params.end_line > capped_end)
        )
        numbered = "\n".join(
            f"{idx}: {lines[idx - 1]}"
            for idx in range(start, capped_end + 1)
        ) if total_lines else ""

        return {
            "file_path": params.file_path,
            "language": entry["language"],
            "start_line": start,
            "end_line": capped_end,
            "total_lines": total_lines,
            "lines_truncated": truncated_lines,
            "content": numbered,
        }

    def _search_function_definitions(
        self,
        params: SearchFunctionDefinitionsInput,
    ) -> list[dict[str, Any]]:
        matches = repository_context_service.find_symbol_definitions(
            self.ctx, params.symbol_name
        )
        return [m for m in matches if m.get("kind") in ("function", "method")][: params.limit]

    def _search_class_definitions(
        self,
        params: SearchClassDefinitionsInput,
    ) -> list[dict[str, Any]]:
        matches = repository_context_service.find_symbol_definitions(
            self.ctx, params.symbol_name
        )
        return [m for m in matches if m.get("kind") == "class"][: params.limit]

    def _find_symbol_references(
        self,
        params: FindSymbolReferencesInput,
    ) -> list[dict[str, Any]]:
        return repository_context_service.find_symbol_references(
            self.ctx, params.symbol_name
        )[: params.limit]

    def _inspect_file_dependencies(
        self,
        params: InspectFileDependenciesInput,
    ) -> dict[str, Any]:
        if params.file_path not in self.ctx.files and params.file_path not in self._files:
            raise FileNotFoundError(
                f"File '{params.file_path}' is not indexed in '{self.repository_name}'"
            )
        imports = self.ctx.dependency_graph.edges.get(params.file_path, [])[: params.limit]
        imported_by = self.ctx.dependency_graph.reverse_edges.get(params.file_path, [])[: params.limit]
        related = repository_context_service.get_related_files(
            self.ctx,
            [params.file_path],
            depth=params.depth,
            max_files=params.limit,
        )
        summary = self.ctx.files.get(params.file_path)
        return {
            "file_path": params.file_path,
            "role": summary.role if summary else "module",
            "imports": imports,
            "imported_by": imported_by,
            "related_files": related,
        }

    def _retrieve_code_chunks(
        self,
        params: RetrieveCodeChunksInput,
    ) -> list[dict[str, Any]]:
        if params.focus_files:
            hits = self.rag.retrieve_related_context(
                ctx=self.ctx,
                focus_files=params.focus_files,
                query=params.query,
                top_k=params.top_k,
                db=self.db,
                repository_id=self.repository_id,
                organization_id=self.organization_id,
            )
        else:
            hits = self.rag.search(
                repository_name=self.repository_name,
                commit_sha=self.commit_sha,
                query=params.query,
                top_k=params.top_k,
                db=self.db,
                repository_id=self.repository_id,
                organization_id=self.organization_id,
            )
        return [h.model_dump() for h in hits]

    def _get_previous_review_findings(
        self,
        params: GetPreviousReviewFindingsInput,
    ) -> list[dict[str, Any]]:
        if self._previous_findings:
            items = [
                f
                for f in self._previous_findings
                if not params.file_path or f.get("file_path") == params.file_path
            ]
            return items[: params.limit]

        if self.db is None:
            return []

        stmt = (
            select(Finding)
            .join(Review, Finding.review_id == Review.id)
            .outerjoin(PullRequest, Review.pull_request_id == PullRequest.id)
            .join(
                Repository,
                or_(
                    Review.repository_id == Repository.id,
                    PullRequest.repository_id == Repository.id,
                ),
            )
            .where(Repository.full_name == self.repository_name)
        )
        if self.repository_id is not None:
            stmt = stmt.where(Repository.id == self.repository_id)
        if self.organization_id is not None:
            stmt = stmt.where(Repository.organization_id == self.organization_id)
        if self.user_id is not None:
            stmt = stmt.where(
                authorization_service.accessible_repository_filter(
                    user_id=self.user_id,
                    organization_id=self.organization_id,
                )
            )
        if params.file_path:
            stmt = stmt.where(Finding.file_path == params.file_path)
        stmt = stmt.order_by(Finding.id.desc()).limit(params.limit)

        rows = self.db.execute(stmt).scalars().all()
        return [
            {
                "id": row.id,
                "source": row.source,
                "file_path": row.file_path,
                "category": row.category,
                "severity": row.severity,
                "title": row.title,
                "description": row.description,
                "line": row.line,
                "recommendation": row.recommendation,
            }
            for row in rows
        ]

    def _get_repository_architecture(
        self,
        _params: GetRepositoryArchitectureInput,
    ) -> dict[str, Any]:
        return {
            "repository": self.ctx.repository,
            "branch": self.ctx.branch,
            "commit_sha": self.ctx.commit_sha,
            "languages": self.ctx.languages,
            "frameworks": self.ctx.frameworks,
            "key_directories": self.ctx.key_directories,
            "entry_points": self.ctx.entry_points,
            "components": self.ctx.components,
            "external_dependencies": self.ctx.dependency_graph.external_dependencies[:30],
            "architecture_summary": self.ctx.architecture_summary,
        }
