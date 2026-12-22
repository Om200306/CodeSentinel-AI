import logging
import threading
import time
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.agents.token_budget import filter_reviewable_files
from app.config import settings
from app.core.metrics import metrics_registry
from app.models import CodeChunk, Repository
from app.schemas.repository_context import RepositoryContext
from app.services.code_chunker import ChunkDraft, code_chunker
from app.services.embedding_service import cosine_similarity, embedding_service
from app.services.repository_context_service import repository_context_service

logger = logging.getLogger(__name__)


class RetrievedCodeChunk(BaseModel):
    repository_name: str
    branch: str
    commit_sha: str
    file_path: str
    language: str
    class_name: str | None = None
    function_name: str | None = None
    start_line: int
    end_line: int
    content: str
    score: float


@dataclass
class StoredChunkRecord:
    repository_name: str
    branch: str
    commit_sha: str
    file_path: str
    language: str
    class_name: str | None
    function_name: str | None
    start_line: int
    end_line: int
    content_hash: str
    content: str
    embedding: list[float]
    embedding_model: str
    organization_id: int | None = None
    repository_id: int | None = None


class VectorStore(Protocol):
    def get_cached_embeddings(
        self,
        content_hashes: set[str],
        embedding_model: str,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> dict[str, list[float]]: ...

    def get_commit_chunks(
        self,
        repository_name: str,
        commit_sha: str,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[StoredChunkRecord]: ...

    def replace_file_chunks(
        self,
        repository_name: str,
        commit_sha: str,
        file_paths: set[str],
        records: list[StoredChunkRecord],
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> None: ...


class InMemoryVectorStore:
    """In-memory vector store partitioned strictly by (repository_name, commit_sha)."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], list[StoredChunkRecord]] = {}
        self._hash_cache: dict[tuple[str, str], list[float]] = {}

    def get_cached_embeddings(
        self,
        content_hashes: set[str],
        embedding_model: str,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> dict[str, list[float]]:
        return {
            h: self._hash_cache[(embedding_model, h)]
            for h in content_hashes
            if (embedding_model, h) in self._hash_cache
        }

    def get_commit_chunks(
        self,
        repository_name: str,
        commit_sha: str,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[StoredChunkRecord]:
        items = list(self._records.get((repository_name, commit_sha), []))
        if repository_id is not None:
            items = [item for item in items if item.repository_id == repository_id]
        if organization_id is not None:
            items = [item for item in items if item.organization_id == organization_id]
        return items

    def replace_file_chunks(
        self,
        repository_name: str,
        commit_sha: str,
        file_paths: set[str],
        records: list[StoredChunkRecord],
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> None:
        key = (repository_name, commit_sha)
        existing = [
            rec
            for rec in self._records.get(key, [])
            if not (
                rec.file_path in file_paths
                and (repository_id is None or rec.repository_id == repository_id)
                and (organization_id is None or rec.organization_id == organization_id)
            )
        ]
        for rec in records:
            self._hash_cache[(rec.embedding_model, rec.content_hash)] = rec.embedding
        self._records[key] = existing + list(records)


class PostgresVectorStore:
    """PostgreSQL-backed vector store using CodeChunk rows isolated by repo and commit."""

    def get_cached_embeddings(
        self,
        content_hashes: set[str],
        embedding_model: str,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> dict[str, list[float]]:
        if db is None or not content_hashes:
            return {}
        filters = [
            CodeChunk.embedding_model == embedding_model,
            CodeChunk.content_hash.in_(list(content_hashes)),
        ]
        if repository_id is not None:
            filters.append(CodeChunk.repository_id == repository_id)
        if organization_id is not None:
            filters.append(
                CodeChunk.repository_id.in_(
                    select(Repository.id).where(Repository.organization_id == organization_id)
                )
            )
        rows = db.execute(
            select(CodeChunk.content_hash, CodeChunk.embedding).where(*filters)
        ).all()
        return {content_hash: list(embedding) for content_hash, embedding in rows}

    def get_commit_chunks(
        self,
        repository_name: str,
        commit_sha: str,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[StoredChunkRecord]:
        if db is None:
            return []
        filters = [
            CodeChunk.repository_name == repository_name,
            CodeChunk.commit_sha == commit_sha,
        ]
        if repository_id is not None:
            filters.append(CodeChunk.repository_id == repository_id)
        if organization_id is not None:
            filters.append(
                CodeChunk.repository_id.in_(
                    select(Repository.id).where(Repository.organization_id == organization_id)
                )
            )
        rows = db.scalars(select(CodeChunk).where(*filters)).all()
        return [
            StoredChunkRecord(
                repository_name=row.repository_name,
                branch=row.branch,
                commit_sha=row.commit_sha,
                file_path=row.file_path,
                language=row.language,
                class_name=row.class_name,
                function_name=row.function_name,
                start_line=row.start_line,
                end_line=row.end_line,
                content_hash=row.content_hash,
                content=row.content,
                embedding=list(row.embedding),
                embedding_model=row.embedding_model,
                organization_id=organization_id,
                repository_id=row.repository_id,
            )
            for row in rows
        ]

    def replace_file_chunks(
        self,
        repository_name: str,
        commit_sha: str,
        file_paths: set[str],
        records: list[StoredChunkRecord],
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> None:
        if db is None:
            raise ValueError("Database session is required for PostgresVectorStore.")
        try:
            if file_paths:
                del_filters = [
                    CodeChunk.repository_name == repository_name,
                    CodeChunk.commit_sha == commit_sha,
                    CodeChunk.file_path.in_(list(file_paths)),
                ]
                if repository_id is not None:
                    del_filters.append(CodeChunk.repository_id == repository_id)
                if organization_id is not None:
                    del_filters.append(
                        CodeChunk.repository_id.in_(
                            select(Repository.id).where(Repository.organization_id == organization_id)
                        )
                    )
                db.execute(delete(CodeChunk).where(*del_filters))
            for rec in records:
                db.add(
                    CodeChunk(
                        repository_id=rec.repository_id if rec.repository_id is not None else repository_id,
                        repository_name=rec.repository_name,
                        branch=rec.branch,
                        commit_sha=rec.commit_sha,
                        file_path=rec.file_path,
                        language=rec.language,
                        class_name=rec.class_name,
                        function_name=rec.function_name,
                        start_line=rec.start_line,
                        end_line=rec.end_line,
                        content_hash=rec.content_hash,
                        content=rec.content,
                        embedding=rec.embedding,
                        embedding_model=rec.embedding_model,
                    )
                )
            db.commit()
        except Exception:
            db.rollback()
            raise


class RAGService:
    """Commit-isolated RAG indexing and semantic retrieval service."""

    def __init__(self, store: VectorStore | None = None):
        if store is not None:
            self._store = store
        elif settings.VECTOR_STORE_PROVIDER.lower() == "memory":
            self._store = InMemoryVectorStore()
        else:
            self._store = PostgresVectorStore()
        self._index_lock = threading.RLock()

    @property
    def store(self) -> VectorStore:
        return self._store

    @staticmethod
    def _resolve_organization_id(
        *,
        db: Session | None,
        repository_id: int | None,
        organization_id: int | None,
    ) -> int | None:
        if repository_id is not None and db is not None:
            repo_org_id = db.scalar(
                select(Repository.organization_id).where(Repository.id == repository_id)
            )
            if (
                organization_id is not None
                and repo_org_id is not None
                and repo_org_id != organization_id
            ):
                raise PermissionError("Repository organization mismatch for RAG operation.")
            return organization_id if organization_id is not None else repo_org_id
        return organization_id

    def index_files(
        self,
        *,
        repository_name: str,
        branch: str,
        commit_sha: str,
        files: list[dict],
        organization_id: int | None = None,
        repository_id: int | None = None,
        db: Session | None = None,
        prune_stale_files: bool = True,
    ) -> dict[str, int]:
        """Chunk and incrementally index files for a specific repository and commit."""
        started = time.monotonic()
        stage_started = started
        stage_durations: dict[str, float] = {}
        if not settings.RAG_ENABLED:
            metrics_registry.record_rag_indexing(status="skipped", duration_seconds=0.0)
            return {"indexed_chunks": 0, "embedded_chunks": 0, "reused_chunks": 0}

        reviewable_files, _ = filter_reviewable_files(files)
        stage_durations["repository_loading"] = time.monotonic() - stage_started
        stage_started = time.monotonic()
        drafts: list[ChunkDraft] = []

        for file in reviewable_files:
            file_path = file.get("file_path", "")
            content = file.get("content", "")
            language = file.get("language", "Unknown")
            if not file_path or not isinstance(content, str) or not content.strip():
                continue
            drafts.extend(
                code_chunker.chunk_file(
                    repository_name=repository_name,
                    branch=branch,
                    commit_sha=commit_sha,
                    file_path=file_path,
                    language=language,
                    content=content,
                )
            )
        stage_durations["chunking"] = time.monotonic() - stage_started

        if not drafts:
            metrics_registry.record_rag_indexing(
                status="skipped",
                duration_seconds=time.monotonic() - started,
            )
            return {"indexed_chunks": 0, "embedded_chunks": 0, "reused_chunks": 0}

        timeout_budget = max(1.0, float(settings.RAG_INDEXING_TIMEOUT_SECONDS))
        deadline = started + timeout_budget

        resolved_org_id = self._resolve_organization_id(
            db=db,
            repository_id=repository_id,
            organization_id=organization_id,
        )
        try:
            with self._index_lock:
                _, model = embedding_service.resolve_provider_and_model()
                existing_commit_chunks = self._store.get_commit_chunks(
                    repository_name,
                    commit_sha,
                    db=db,
                    repository_id=repository_id,
                    organization_id=resolved_org_id,
                )
            existing_by_key = {
                (c.file_path, c.start_line, c.end_line, c.content_hash, c.embedding_model): c.embedding
                for c in existing_commit_chunks
            }

            all_hashes = {d.content_hash for d in drafts}
            cached_vectors = self._store.get_cached_embeddings(
                all_hashes,
                model,
                db=db,
                repository_id=repository_id,
                organization_id=resolved_org_id,
            )
            # Also reuse vectors already stored on this commit to avoid re-embedding unchanged chunks.
            for draft in drafts:
                if draft.content_hash not in cached_vectors:
                    existing_vec = existing_by_key.get(
                        (draft.file_path, draft.start_line, draft.end_line, draft.content_hash, model)
                    )
                    if existing_vec is not None:
                        cached_vectors[draft.content_hash] = existing_vec

            to_embed_indices: list[int] = []
            to_embed_texts: list[str] = []
            to_embed_hashes: list[str] = []

            for idx, draft in enumerate(drafts):
                if draft.content_hash not in cached_vectors:
                    to_embed_indices.append(idx)
                    to_embed_texts.append(self._format_for_embedding(draft))
                    to_embed_hashes.append(draft.content_hash)

            embedded_count = 0
            embed_started = time.monotonic()
            if to_embed_texts:
                new_vectors, model = embedding_service.embed_texts(
                    to_embed_texts,
                    cache_keys=to_embed_hashes,
                    deadline_monotonic=deadline,
                )
                for idx, vec in zip(to_embed_indices, new_vectors, strict=True):
                    cached_vectors[drafts[idx].content_hash] = vec
                embedded_count = len(new_vectors)
            stage_durations["embedding_generation"] = time.monotonic() - embed_started

            # Skip DB write for files whose exact chunks are already stored at this commit.
            dirty_files: set[str] = set()
            for draft in drafts:
                key = (
                    draft.file_path,
                    draft.start_line,
                    draft.end_line,
                    draft.content_hash,
                    model,
                )
                if key not in existing_by_key:
                    dirty_files.add(draft.file_path)

            current_paths = {d.file_path for d in drafts}
            stale_files = (
                {c.file_path for c in existing_commit_chunks} - current_paths
                if prune_stale_files
                else set()
            )
            dirty_files |= stale_files
            write_started = time.monotonic()
            if dirty_files:
                records_to_write = [
                    StoredChunkRecord(
                        organization_id=resolved_org_id,
                        repository_id=repository_id,
                        repository_name=draft.repository_name,
                        branch=draft.branch,
                        commit_sha=draft.commit_sha,
                        file_path=draft.file_path,
                        language=draft.language,
                        class_name=draft.class_name,
                        function_name=draft.function_name,
                        start_line=draft.start_line,
                        end_line=draft.end_line,
                        content_hash=draft.content_hash,
                        content=draft.content,
                        embedding=cached_vectors[draft.content_hash],
                        embedding_model=model,
                    )
                    for draft in drafts
                    if draft.file_path in dirty_files
                ]
                self._store.replace_file_chunks(
                    repository_name=repository_name,
                    commit_sha=commit_sha,
                    file_paths=dirty_files,
                    records=records_to_write,
                    db=db,
                    repository_id=repository_id,
                    organization_id=resolved_org_id,
                )
            stage_durations["vector_database_writes"] = time.monotonic() - write_started

            duration = time.monotonic() - started
            metrics_registry.record_rag_indexing(
                status="ok",
                duration_seconds=duration,
                embedded_chunks=embedded_count,
                stage_durations=stage_durations,
            )
            logger.info(
                "RAG indexing completed for %s@%s: indexed_chunks=%d embedded_chunks=%d reused_chunks=%d duration_ms=%.1f",
                repository_name,
                commit_sha[:12],
                len(drafts),
                embedded_count,
                len(drafts) - embedded_count,
                duration * 1000.0,
            )
            return {
                "indexed_chunks": len(drafts),
                "embedded_chunks": embedded_count,
                "reused_chunks": len(drafts) - embedded_count,
            }
        except TimeoutError:
            duration = time.monotonic() - started
            metrics_registry.record_rag_indexing(
                status="timeout",
                duration_seconds=duration,
                stage_durations=stage_durations,
            )
            raise
        except Exception:
            duration = time.monotonic() - started
            metrics_registry.record_rag_indexing(status="error", duration_seconds=duration, stage_durations=stage_durations)
            raise

    def index_incremental_commit(
        self,
        *,
        repository_name: str,
        branch: str,
        base_commit_sha: str,
        new_commit_sha: str,
        changed_files: list[dict],
        deleted_paths: set[str] | None = None,
        organization_id: int | None = None,
        repository_id: int | None = None,
        db: Session | None = None,
    ) -> dict[str, int]:
        """Carry forward unchanged chunks from base_commit_sha and embed only changed files."""
        resolved_org_id = self._resolve_organization_id(
            db=db,
            repository_id=repository_id,
            organization_id=organization_id,
        )
        deleted = set(deleted_paths or set())
        changed_paths = {f.get("file_path", "") for f in changed_files if f.get("file_path")}
        excluded = deleted | changed_paths

        base_chunks = self._store.get_commit_chunks(
            repository_name,
            base_commit_sha,
            db=db,
            repository_id=repository_id,
            organization_id=resolved_org_id,
        )
        carried_records = [
            StoredChunkRecord(
                organization_id=resolved_org_id if resolved_org_id is not None else rec.organization_id,
                repository_id=repository_id or rec.repository_id,
                repository_name=repository_name,
                branch=branch,
                commit_sha=new_commit_sha,
                file_path=rec.file_path,
                language=rec.language,
                class_name=rec.class_name,
                function_name=rec.function_name,
                start_line=rec.start_line,
                end_line=rec.end_line,
                content_hash=rec.content_hash,
                content=rec.content,
                embedding=rec.embedding,
                embedding_model=rec.embedding_model,
            )
            for rec in base_chunks
            if rec.file_path not in excluded
        ]
        if carried_records:
            carried_paths = {r.file_path for r in carried_records}
            self._store.replace_file_chunks(
                repository_name=repository_name,
                commit_sha=new_commit_sha,
                file_paths=carried_paths,
                records=carried_records,
                db=db,
                repository_id=repository_id,
                organization_id=resolved_org_id,
            )

        changed_stats = self.index_files(
            repository_name=repository_name,
            branch=branch,
            commit_sha=new_commit_sha,
            files=changed_files,
            organization_id=resolved_org_id,
            repository_id=repository_id,
            db=db,
            prune_stale_files=False,
        )
        return {
            "carried_chunks": len(carried_records),
            **changed_stats,
        }

    def search(
        self,
        *,
        repository_name: str,
        commit_sha: str,
        query: str,
        top_k: int | None = None,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
        allow_latest_commit_fallback: bool = False,
    ) -> list[RetrievedCodeChunk]:
        """Perform semantic code search scoped to organization, repository, and commit."""
        limit = top_k or settings.RAG_TOP_K
        resolved_org_id = self._resolve_organization_id(
            db=db,
            repository_id=repository_id,
            organization_id=organization_id,
        )
        chunks = self._store.get_commit_chunks(
            repository_name,
            commit_sha,
            db=db,
            repository_id=repository_id,
            organization_id=resolved_org_id,
        )
        if not chunks and allow_latest_commit_fallback and db is not None:
            fallback_filters = [CodeChunk.repository_name == repository_name]
            if repository_id is not None:
                fallback_filters.append(CodeChunk.repository_id == repository_id)
            if resolved_org_id is not None:
                fallback_filters.append(
                    CodeChunk.repository_id.in_(
                        select(Repository.id).where(Repository.organization_id == resolved_org_id)
                    )
                )
            latest_sha = db.scalar(
                select(CodeChunk.commit_sha)
                .where(*fallback_filters)
                .order_by(CodeChunk.created_at.desc(), CodeChunk.id.desc())
                .limit(1)
            )
            if latest_sha and latest_sha != commit_sha:
                chunks = self._store.get_commit_chunks(
                    repository_name,
                    latest_sha,
                    db=db,
                    repository_id=repository_id,
                    organization_id=resolved_org_id,
                )
        if not chunks:
            return []

        query_vec, model = embedding_service.embed_query(query)
        query_terms = {
            part.lower()
            for part in query.replace("/", " ").replace(".", " ").split()
            if len(part) >= 2
        }

        scored: list[RetrievedCodeChunk] = []
        for chunk in chunks:
            sim = (
                cosine_similarity(query_vec, chunk.embedding)
                if chunk.embedding_model == model
                else 0.0
            )
            lexical_bonus = self._lexical_boost(chunk, query_terms)
            scored.append(
                RetrievedCodeChunk(
                    repository_name=chunk.repository_name,
                    branch=chunk.branch,
                    commit_sha=chunk.commit_sha,
                    file_path=chunk.file_path,
                    language=chunk.language,
                    class_name=chunk.class_name,
                    function_name=chunk.function_name,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    content=chunk.content,
                    score=round(sim + lexical_bonus, 4),
                )
            )

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:limit]

    def retrieve_related_context(
        self,
        *,
        ctx: RepositoryContext,
        focus_files: list[str],
        query: str,
        top_k: int = 8,
        db: Session | None = None,
        repository_id: int | None = None,
        organization_id: int | None = None,
    ) -> list[RetrievedCodeChunk]:
        """Retrieve semantic hits prioritized with dependency-graph neighbors."""
        related_paths = set(
            repository_context_service.get_related_files(ctx, focus_files, depth=2, max_files=16)
        )
        candidates = self.search(
            repository_name=ctx.repository,
            commit_sha=ctx.commit_sha,
            query=query,
            top_k=max(top_k * 2, 16),
            db=db,
            repository_id=repository_id,
            organization_id=organization_id,
            allow_latest_commit_fallback=True,
        )
        for item in candidates:
            if item.file_path in related_paths:
                item.score = round(item.score + 0.15, 4)
        candidates.sort(key=lambda item: item.score, reverse=True)
        return candidates[:top_k]

    @staticmethod
    def _format_for_embedding(draft: ChunkDraft) -> str:
        header = (
            f"file: {draft.file_path} language: {draft.language} "
            f"class: {draft.class_name or ''} function: {draft.function_name or ''}"
        )
        return f"{header}\n{draft.content}"

    @staticmethod
    def _lexical_boost(chunk: StoredChunkRecord, query_terms: set[str]) -> float:
        if not query_terms:
            return 0.0
        haystack = " ".join(
            part
            for part in (
                chunk.file_path,
                chunk.class_name or "",
                chunk.function_name or "",
            )
            if part
        ).lower()
        hits = sum(1 for term in query_terms if term in haystack)
        return min(0.25, hits * 0.08)


rag_service = RAGService()
