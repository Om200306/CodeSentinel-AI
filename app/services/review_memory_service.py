import hashlib
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import Repository, ReviewMemory
from app.schemas.review_memory import (
    MemoryRevalidationSummary,
    RevalidatedMemoryItem,
    ReviewMemoryItem,
)
from app.services.embedding_service import cosine_similarity, embedding_service

_WS_RE = re.compile(r"\s+")


def compute_finding_fingerprint(finding: dict[str, Any]) -> str:
    """Create a deterministic repository-scoped fingerprint for a finding."""
    file_path = str(finding.get("file_path") or "").strip().lower()
    category = str(finding.get("category") or "").strip().lower()
    title = _WS_RE.sub(" ", str(finding.get("title") or "").strip().lower())
    anchor = str(
        finding.get("rule_id") or finding.get("symbol") or ""
    ).strip().lower()
    raw = f"{category}|{file_path}|{title}|{anchor}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ReviewMemoryService:
    """PostgreSQL + vector-assisted review memory with commit revalidation."""

    def is_memory_enabled(self, db: Session, repository_id: int) -> bool:
        enabled = db.scalar(
            select(Repository.memory_enabled).where(Repository.id == repository_id)
        )
        return bool(enabled) if enabled is not None else False

    def set_repository_memory_enabled(
        self,
        db: Session,
        repository_id: int,
        enabled: bool,
    ) -> Repository | None:
        repo = db.get(Repository, repository_id)
        if repo is None:
            return None
        try:
            repo.memory_enabled = enabled
            db.commit()
            db.refresh(repo)
            return repo
        except Exception:
            db.rollback()
            raise

    def record_review_findings(
        self,
        *,
        db: Session,
        repository_id: int,
        review_id: int | None,
        commit_sha: str | None,
        findings: list[dict[str, Any]],
        reviewed_files: set[str] | None = None,
    ) -> list[ReviewMemory]:
        """Persist findings into ReviewMemory, detecting recurring and addressed issues."""
        if not self.is_memory_enabled(db, repository_id):
            return []

        now = datetime.now(UTC)
        deduped_by_fp: dict[str, dict[str, Any]] = {}
        for item in findings:
            if not item.get("file_path") or not item.get("title"):
                continue
            fp = compute_finding_fingerprint(item)
            deduped_by_fp.setdefault(fp, item)

        texts_for_embed: list[str] = []
        fp_order: list[str] = []
        for fp, item in deduped_by_fp.items():
            fp_order.append(fp)
            texts_for_embed.append(
                f"{item.get('file_path', '')} {item.get('category', '')} "
                f"{item.get('title', '')} {item.get('description', '')}"
            )

        embeddings: dict[str, list[float]] = {}
        model_name: str | None = None
        if texts_for_embed:
            try:
                vectors, model_name = embedding_service.embed_texts(
                    texts_for_embed, cache_keys=fp_order
                )
                embeddings = dict(zip(fp_order, vectors, strict=True))
            except Exception:  # noqa: BLE001
                embeddings = {}
                model_name = None

        try:
            existing_rows = {
                row.fingerprint: row
                for row in db.scalars(
                    select(ReviewMemory).where(
                        ReviewMemory.repository_id == repository_id,
                    )
                ).all()
            }

            saved: list[ReviewMemory] = []
            for fp, item in deduped_by_fp.items():
                evidence = item.get("evidence")
                if not evidence and item.get("description"):
                    evidence = None
                existing = existing_rows.get(fp)

                if existing is not None:
                    existing.last_review_id = review_id
                    existing.commit_sha = commit_sha
                    existing.last_seen_at = now
                    existing.line = item.get("line")
                    existing.severity = str(item.get("severity") or existing.severity)
                    existing.description = str(
                        item.get("description") or existing.description
                    )
                    if item.get("recommendation"):
                        existing.recommendation = str(item["recommendation"])
                    if evidence:
                        existing.evidence_snippet = str(evidence)
                    if fp in embeddings:
                        existing.embedding = embeddings[fp]
                        existing.embedding_model = model_name

                    if existing.status != "dismissed":
                        existing.occurrence_count += 1
                        existing.is_recurring = True
                        existing.status = "recurring"

                    saved.append(existing)
                else:
                    row = ReviewMemory(
                        repository_id=repository_id,
                        last_review_id=review_id,
                        fingerprint=fp,
                        file_path=str(item["file_path"]),
                        category=str(item.get("category") or "quality"),
                        severity=str(item.get("severity") or "info"),
                        title=str(item["title"])[:500],
                        description=str(item.get("description") or item["title"]),
                        recommendation=(
                            str(item["recommendation"])
                            if item.get("recommendation")
                            else None
                        ),
                        evidence_snippet=str(evidence) if evidence else None,
                        line=item.get("line"),
                        commit_sha=commit_sha,
                        status="open",
                        occurrence_count=1,
                        is_recurring=False,
                        embedding=embeddings.get(fp),
                        embedding_model=model_name,
                        first_seen_at=now,
                        last_seen_at=now,
                    )
                    db.add(row)
                    saved.append(row)

            # Mark open/recurring findings in explicitly reviewed files as addressed
            # if they did not reproduce in the current review of those files.
            if reviewed_files:
                seen_fps = set(deduped_by_fp.keys())
                for fp, existing in existing_rows.items():
                    if (
                        existing.file_path in reviewed_files
                        and existing.status in ("open", "recurring")
                        and fp not in seen_fps
                    ):
                        existing.status = "addressed"
                        existing.last_review_id = review_id
                        existing.updated_at = now

            db.commit()
            for row in saved:
                db.refresh(row)
            return saved
        except Exception:
            db.rollback()
            raise

    def retrieve_and_revalidate(
        self,
        *,
        db: Session,
        repository_id: int,
        current_files: list[dict[str, Any]],
        current_findings: list[dict[str, Any]] | None = None,
        focus_files: list[str] | None = None,
        query: str = "",
        limit: int = 15,
    ) -> MemoryRevalidationSummary:
        """Retrieve relevant historical memory and revalidate against the current commit."""
        if not self.is_memory_enabled(db, repository_id):
            return MemoryRevalidationSummary(
                repository_id=repository_id,
                memory_enabled=False,
            )

        rows = db.scalars(
            select(ReviewMemory)
            .where(ReviewMemory.repository_id == repository_id)
            .order_by(ReviewMemory.last_seen_at.desc(), ReviewMemory.id.desc())
        ).all()

        if not rows:
            return MemoryRevalidationSummary(
                repository_id=repository_id,
                memory_enabled=True,
            )

        file_content_map = {
            f["file_path"]: f.get("content", "")
            for f in current_files
            if f.get("file_path")
        }
        focus_set = set(focus_files or file_content_map.keys())
        current_fps = {
            compute_finding_fingerprint(item)
            for item in (current_findings or [])
            if item.get("file_path") and item.get("title")
        }

        query_vec: list[float] | None = None
        query_model: str | None = None
        if query.strip():
            try:
                query_vec, query_model = embedding_service.embed_query(query)
            except Exception:  # noqa: BLE001
                query_vec = None
                query_model = None

        dismissed_fps = [r.fingerprint for r in rows if r.status == "dismissed"]
        addressed_items = [
            ReviewMemoryItem.model_validate(r)
            for r in rows
            if r.status in ("addressed", "accepted")
        ]
        recurring_items = [
            ReviewMemoryItem.model_validate(r)
            for r in rows
            if (r.is_recurring or r.occurrence_count >= 2)
            and r.status not in ("dismissed", "addressed")
        ]
        repeated_vulns = [
            item for item in recurring_items if item.category.lower() == "security"
        ]

        scored: list[RevalidatedMemoryItem] = []
        for row in rows:
            if row.status == "dismissed":
                continue

            revalidation = self._revalidate_row(
                row=row,
                file_content_map=file_content_map,
                current_fps=current_fps,
            )

            score = 0.0
            if row.file_path in focus_set:
                score += 0.5
            elif row.file_path in file_content_map:
                score += 0.25
            if row.is_recurring:
                score += 0.2
            if row.category.lower() == "security":
                score += 0.1
            if (
                query_vec is not None
                and row.embedding
                and row.embedding_model == query_model
            ):
                score += max(0.0, cosine_similarity(query_vec, row.embedding))

            scored.append(
                RevalidatedMemoryItem(
                    memory=ReviewMemoryItem.model_validate(row),
                    relevance_score=round(score, 4),
                    revalidation_status=revalidation,
                )
            )

        scored.sort(key=lambda item: item.relevance_score, reverse=True)
        top_relevant = scored[:limit]

        still_present = [
            item
            for item in top_relevant
            if item.revalidation_status
            in ("reproduced_in_current_commit", "evidence_present_in_current_commit")
        ]
        resolved_since = [
            item
            for item in top_relevant
            if item.revalidation_status == "not_reproduced_in_current_commit"
        ]

        return MemoryRevalidationSummary(
            repository_id=repository_id,
            memory_enabled=True,
            relevant_memories=top_relevant,
            recurring_issues=recurring_items,
            repeated_vulnerabilities=repeated_vulns,
            dismissed_fingerprints=dismissed_fps,
            addressed_memories=addressed_items,
            still_present_in_current_commit=still_present,
            resolved_since_last_review=resolved_since,
        )

    @staticmethod
    def _revalidate_row(
        *,
        row: ReviewMemory,
        file_content_map: dict[str, str],
        current_fps: set[str],
    ) -> str:
        if row.fingerprint in current_fps:
            return "reproduced_in_current_commit"

        if row.file_path not in file_content_map:
            return "file_not_in_diff"

        content = file_content_map[row.file_path]
        snippet = (row.evidence_snippet or "").strip()
        if snippet:
            content_lines = {ln.strip() for ln in content.splitlines()}
            meaningful_lines = [
                ln.strip()
                for ln in snippet.splitlines()
                if len(ln.strip()) >= 10
            ]
            if meaningful_lines and any(ln in content_lines for ln in meaningful_lines):
                return "evidence_present_in_current_commit"

        return "not_reproduced_in_current_commit"

    @staticmethod
    def apply_memory_to_findings(
        findings: list[dict[str, Any]],
        summary: MemoryRevalidationSummary,
    ) -> list[dict[str, Any]]:
        """Suppress dismissed historical findings and annotate recurring ones."""
        if not summary.memory_enabled:
            return list(findings)

        dismissed = set(summary.dismissed_fingerprints)
        active_by_fp = {
            item.memory.fingerprint: item.memory
            for item in summary.relevant_memories
        }
        for rec in summary.recurring_issues:
            active_by_fp.setdefault(rec.fingerprint, rec)

        filtered: list[dict[str, Any]] = []
        for finding in findings:
            fp = compute_finding_fingerprint(finding)
            if fp in dismissed:
                continue
            enriched = dict(finding)
            matched = active_by_fp.get(fp)
            if matched is not None:
                enriched["is_recurring"] = True
                enriched["recurrence_count"] = matched.occurrence_count + 1
                enriched["memory_id"] = matched.id
                enriched["memory_status"] = matched.status
            filtered.append(enriched)
        return filtered

    def list_memories(
        self,
        *,
        db: Session,
        repository_id: int,
        status: str | None = None,
        category: str | None = None,
        file_path: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ReviewMemory], int]:
        stmt = select(ReviewMemory).where(ReviewMemory.repository_id == repository_id)
        count_stmt = select(func.count(ReviewMemory.id)).where(
            ReviewMemory.repository_id == repository_id
        )

        if status:
            stmt = stmt.where(ReviewMemory.status == status)
            count_stmt = count_stmt.where(ReviewMemory.status == status)
        if category:
            stmt = stmt.where(ReviewMemory.category == category)
            count_stmt = count_stmt.where(ReviewMemory.category == category)
        if file_path:
            stmt = stmt.where(ReviewMemory.file_path == file_path)
            count_stmt = count_stmt.where(ReviewMemory.file_path == file_path)

        total = int(db.scalar(count_stmt) or 0)
        items = list(
            db.scalars(
                stmt.order_by(ReviewMemory.last_seen_at.desc(), ReviewMemory.id.desc())
                .offset(offset)
                .limit(limit)
            ).all()
        )
        return items, total

    def update_memory_status(
        self,
        *,
        db: Session,
        repository_id: int,
        memory_id: int,
        new_status: str,
        resolution_note: str | None = None,
    ) -> ReviewMemory | None:
        row = db.scalar(
            select(ReviewMemory).where(
                ReviewMemory.id == memory_id,
                ReviewMemory.repository_id == repository_id,
            )
        )
        if row is None:
            return None
        try:
            row.status = new_status
            if resolution_note is not None:
                row.resolution_note = resolution_note
            row.updated_at = datetime.now(UTC)
            db.commit()
            db.refresh(row)
            return row
        except Exception:
            db.rollback()
            raise

    def delete_memory(
        self,
        *,
        db: Session,
        repository_id: int,
        memory_id: int,
    ) -> bool:
        row = db.scalar(
            select(ReviewMemory).where(
                ReviewMemory.id == memory_id,
                ReviewMemory.repository_id == repository_id,
            )
        )
        if row is None:
            return False
        try:
            db.delete(row)
            db.commit()
            return True
        except Exception:
            db.rollback()
            raise

    def clear_repository_memory(
        self,
        *,
        db: Session,
        repository_id: int,
    ) -> int:
        try:
            result = db.execute(
                delete(ReviewMemory).where(ReviewMemory.repository_id == repository_id)
            )
            db.commit()
            return int(result.rowcount or 0)
        except Exception:
            db.rollback()
            raise


review_memory_service = ReviewMemoryService()
