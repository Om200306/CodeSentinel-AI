#!/usr/bin/env python3
"""Read-only Phase 1 pre-migration audit for CodeSentinel AI multi-tenant readiness."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import settings
from app.models import (
    AuthSession,
    BackgroundJob,
    CodeChunk,
    Finding,
    PullRequest,
    Repository,
    Review,
    ReviewComment,
    ReviewMemory,
    TestExecution,
    User,
)
from app.services.job_service import ACTIVE_JOB_STATUSES


def _build_alembic_config(database_url: str) -> Config:
    alembic_ini = ROOT_DIR / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(ROOT_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


def _inspect_alembic_state(engine: Engine, database_url: str) -> dict[str, Any]:
    """Inspect Alembic script heads and current database revision without mutating state."""
    cfg = _build_alembic_config(database_url)
    script = ScriptDirectory.from_config(cfg)
    heads = list(script.get_heads())
    db_revisions: list[str] = []

    inspector = inspect(engine)
    if inspector.has_table("alembic_version"):
        with engine.connect() as conn:
            db_revisions = [
                str(row)
                for row in conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            ]

    return {
        "script_heads": heads,
        "single_head": len(heads) == 1,
        "database_revisions": db_revisions,
        "at_head": bool(len(heads) == 1 and db_revisions == heads),
    }


def _audit_users(db: Session) -> dict[str, Any]:
    total = int(db.scalar(select(func.count(User.id))) or 0)
    active = int(db.scalar(select(func.count(User.id)).where(User.is_active.is_(True))) or 0)
    role_rows = db.execute(select(User.role, func.count(User.id)).group_by(User.role)).all()
    counts_by_role = {str(role): int(count) for role, count in role_rows}

    unexpected_roles = sorted(set(counts_by_role.keys()) - {"admin", "developer", "viewer"})
    bootstrap_usernames = sorted(settings.bootstrap_admin_set)
    matching_bootstrap_users = 0
    if bootstrap_usernames:
        matching_bootstrap_users = int(
            db.scalar(
                select(func.count(User.id)).where(func.lower(User.username).in_(bootstrap_usernames))
            )
            or 0
        )

    return {
        "total": total,
        "active": active,
        "inactive": total - active,
        "counts_by_role": counts_by_role,
        "unexpected_roles": unexpected_roles,
        "bootstrap_admin_usernames_configured": len(bootstrap_usernames),
        "matching_bootstrap_users": matching_bootstrap_users,
    }


def _audit_repositories(db: Session) -> dict[str, Any]:
    total = int(db.scalar(select(func.count(Repository.id))) or 0)
    distinct_owners = int(db.scalar(select(func.count(func.distinct(Repository.user_id)))) or 0)

    rows = db.execute(
        select(
            Repository.id,
            Repository.user_id,
            Repository.github_repo_id,
            Repository.full_name,
        ).order_by(Repository.id.asc())
    ).all()

    by_github_id: dict[int, list[dict[str, Any]]] = defaultdict(list)
    by_full_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
    missing_user_id_count = 0
    for repo_id, user_id, github_repo_id, full_name in rows:
        if user_id is None:
            missing_user_id_count += 1
        entry = {
            "repository_id": int(repo_id),
            "user_id": int(user_id) if user_id is not None else None,
            "github_repo_id": int(github_repo_id),
            "full_name": str(full_name),
        }
        by_github_id[int(github_repo_id)].append(entry)
        by_full_name[str(full_name).strip().lower()].append(entry)

    duplicate_github_repo_ids = [
        {"github_repo_id": gh_id, "count": len(entries), "repositories": entries}
        for gh_id, entries in sorted(by_github_id.items())
        if len(entries) > 1
    ]
    duplicate_full_names = [
        {"full_name": name, "count": len(entries), "repositories": entries}
        for name, entries in sorted(by_full_name.items())
        if len(entries) > 1
    ]

    return {
        "total": total,
        "distinct_legacy_owners": distinct_owners,
        "repositories_without_legacy_user_id": missing_user_id_count,
        "duplicate_github_repo_id_count": len(duplicate_github_repo_ids),
        "duplicate_github_repo_ids": duplicate_github_repo_ids,
        "duplicate_full_name_count": len(duplicate_full_names),
        "duplicate_full_names": duplicate_full_names,
    }


def _audit_reviews_and_prs(db: Session) -> dict[str, Any]:
    total_prs = int(db.scalar(select(func.count(PullRequest.id))) or 0)
    total_reviews = int(db.scalar(select(func.count(Review.id))) or 0)
    total_findings = int(db.scalar(select(func.count(Finding.id))) or 0)
    total_comments = int(db.scalar(select(func.count(ReviewComment.id))) or 0)
    total_test_execs = int(db.scalar(select(func.count(TestExecution.id))) or 0)

    null_repo_reviews = db.execute(
        select(Review.id, Review.pull_request_id, PullRequest.repository_id)
        .outerjoin(PullRequest, Review.pull_request_id == PullRequest.id)
        .where(Review.repository_id.is_(None))
        .order_by(Review.id.asc())
    ).all()

    resolvable_via_pr = 0
    unresolvable_ids: list[int] = []
    for review_id, _pr_id, pr_repo_id in null_repo_reviews:
        if pr_repo_id is not None:
            resolvable_via_pr += 1
        else:
            unresolvable_ids.append(int(review_id))

    return {
        "pull_requests_total": total_prs,
        "reviews_total": total_reviews,
        "reviews_missing_repository_id": len(null_repo_reviews),
        "reviews_resolvable_via_pull_request": resolvable_via_pr,
        "reviews_unresolvable_count": len(unresolvable_ids),
        "reviews_unresolvable_ids": unresolvable_ids[:50],
        "findings_total": total_findings,
        "review_comments_total": total_comments,
        "test_executions_total": total_test_execs,
    }


def _audit_code_chunks(db: Session) -> dict[str, Any]:
    total = int(db.scalar(select(func.count(CodeChunk.id))) or 0)
    null_repo_total = int(
        db.scalar(select(func.count(CodeChunk.id)).where(CodeChunk.repository_id.is_(None))) or 0
    )

    local_repo_null = int(
        db.scalar(
            select(func.count(CodeChunk.id)).where(
                CodeChunk.repository_id.is_(None),
                CodeChunk.repository_name == "local/repository",
            )
        )
        or 0
    )

    null_by_name_rows = db.execute(
        select(CodeChunk.repository_name, func.count(CodeChunk.id))
        .where(CodeChunk.repository_id.is_(None))
        .group_by(CodeChunk.repository_name)
    ).all()

    repo_name_counts: dict[str, int] = defaultdict(int)
    for (repo_full_name,) in db.execute(select(Repository.full_name)).all():
        repo_name_counts[str(repo_full_name).strip().lower()] += 1

    resolvable_chunks = 0
    ambiguous_or_orphaned_chunks = 0
    ambiguous_names: list[str] = []
    for repo_name, chunk_count in null_by_name_rows:
        norm = str(repo_name).strip().lower()
        if norm != "local/repository" and repo_name_counts.get(norm, 0) == 1:
            resolvable_chunks += int(chunk_count)
        else:
            ambiguous_or_orphaned_chunks += int(chunk_count)
            ambiguous_names.append(str(repo_name))

    return {
        "total": total,
        "missing_repository_id": null_repo_total,
        "local_repository_chunks": local_repo_null,
        "resolvable_by_unique_full_name": resolvable_chunks,
        "ambiguous_or_orphaned_chunks": ambiguous_or_orphaned_chunks,
        "ambiguous_or_orphaned_repo_names": sorted(ambiguous_names)[:50],
    }


def _audit_background_jobs(db: Session) -> dict[str, Any]:
    total = int(db.scalar(select(func.count(BackgroundJob.id))) or 0)
    active = int(
        db.scalar(
            select(func.count(BackgroundJob.id)).where(
                BackgroundJob.status.in_(ACTIVE_JOB_STATUSES)
            )
        )
        or 0
    )

    null_repo_jobs = db.execute(
        select(
            BackgroundJob.id,
            BackgroundJob.pull_request_id,
            BackgroundJob.review_id,
            PullRequest.repository_id,
            Review.repository_id,
        )
        .outerjoin(PullRequest, BackgroundJob.pull_request_id == PullRequest.id)
        .outerjoin(Review, BackgroundJob.review_id == Review.id)
        .where(BackgroundJob.repository_id.is_(None))
    ).all()

    resolvable = 0
    unresolvable = 0
    for _job_id, _pr_id, _rev_id, pr_repo_id, rev_repo_id in null_repo_jobs:
        if pr_repo_id is not None or rev_repo_id is not None:
            resolvable += 1
        else:
            unresolvable += 1

    return {
        "total": total,
        "active": active,
        "missing_repository_id": len(null_repo_jobs),
        "resolvable_via_pr_or_review": resolvable,
        "unresolvable_without_payload_lookup": unresolvable,
    }


def _audit_memory_and_sessions(db: Session) -> dict[str, Any]:
    now = datetime.now(UTC)
    memories_total = int(db.scalar(select(func.count(ReviewMemory.id))) or 0)
    sessions_total = int(db.scalar(select(func.count(AuthSession.id))) or 0)
    active_sessions = int(
        db.scalar(
            select(func.count(AuthSession.id)).where(
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
        )
        or 0
    )
    return {
        "review_memories_total": memories_total,
        "auth_sessions_total": sessions_total,
        "auth_sessions_active": active_sessions,
    }


def run_readiness_audit(*, database_url: str) -> dict[str, Any]:
    """Execute read-only pre-migration checks and return structured findings."""
    engine = create_engine(database_url)
    try:
        alembic_state = _inspect_alembic_state(engine, database_url)
        inspector = inspect(engine)
        required_tables = {
            "users",
            "repositories",
            "pull_requests",
            "reviews",
            "findings",
            "review_comments",
            "test_executions",
            "background_jobs",
            "code_chunks",
            "review_memories",
            "auth_sessions",
        }
        present_tables = set(inspector.get_table_names())
        missing_tables = sorted(required_tables - present_tables)

        if missing_tables:
            return {
                "checked_at": datetime.now(UTC).isoformat(),
                "readiness_status": "blocked",
                "alembic": alembic_state,
                "missing_tables": missing_tables,
                "blockers": [
                    f"Missing required baseline table(s): {', '.join(missing_tables)}"
                ],
                "warnings": [],
                "summary": {},
            }

        with Session(engine) as db:
            users = _audit_users(db)
            repositories = _audit_repositories(db)
            reviews_and_prs = _audit_reviews_and_prs(db)
            code_chunks = _audit_code_chunks(db)
            background_jobs = _audit_background_jobs(db)
            memory_and_sessions = _audit_memory_and_sessions(db)

        blockers: list[str] = []
        warnings: list[str] = []

        if not alembic_state["single_head"]:
            blockers.append("Multiple or missing Alembic script heads detected.")
        if users["unexpected_roles"]:
            blockers.append(
                f"Unexpected legacy user roles found: {', '.join(users['unexpected_roles'])}"
            )
        if repositories["repositories_without_legacy_user_id"] > 0:
            warnings.append(
                f"{repositories['repositories_without_legacy_user_id']} repository record(s) have NULL user_id and require manual owner assignment."
            )
        if repositories["duplicate_github_repo_id_count"] > 0:
            blockers.append(
                f"{repositories['duplicate_github_repo_id_count']} github_repo_id(s) registered by multiple users; resolve before enforcing global repository uniqueness."
            )
        if reviews_and_prs["reviews_unresolvable_count"] > 0:
            blockers.append(
                f"{reviews_and_prs['reviews_unresolvable_count']} review(s) have NULL repository_id and cannot be resolved via pull_requests."
            )
        if code_chunks["ambiguous_or_orphaned_chunks"] > 0:
            warnings.append(
                f"{code_chunks['ambiguous_or_orphaned_chunks']} code_chunk(s) have NULL repository_id and no unique repository match (including local/repository); quarantine or delete before Phase 14 NOT NULL."
            )
        if background_jobs["unresolvable_without_payload_lookup"] > 0:
            warnings.append(
                f"{background_jobs['unresolvable_without_payload_lookup']} background_job(s) have NULL repository_id without PR/review links; assign to legacy org or archive before Phase 14."
            )
        if background_jobs["active"] > 0:
            warnings.append(
                f"{background_jobs['active']} active background job(s) currently running/pending; drain workers before schema cutover."
            )
        if users["bootstrap_admin_usernames_configured"] > 0:
            warnings.append(
                "BOOTSTRAP_ADMIN_USERNAMES is configured; migrate bootstrap admins to immutable github_user_id in Phase 3."
            )

        readiness_status = "blocked" if blockers else ("needs_attention" if warnings else "ready")

        return {
            "checked_at": datetime.now(UTC).isoformat(),
            "readiness_status": readiness_status,
            "alembic": alembic_state,
            "missing_tables": [],
            "blockers": blockers,
            "warnings": warnings,
            "summary": {
                "users": users,
                "repositories": repositories,
                "reviews_and_prs": reviews_and_prs,
                "code_chunks": code_chunks,
                "background_jobs": background_jobs,
                "memory_and_sessions": memory_and_sessions,
            },
        }
    finally:
        engine.dispose()


def _print_human_report(report: dict[str, Any]) -> None:
    print(f"[audit] Readiness Status: {report['readiness_status'].upper()}")
    alembic = report["alembic"]
    print(
        f"[audit] Alembic single_head={alembic['single_head']} "
        f"heads={alembic['script_heads']} db_revisions={alembic['database_revisions']}"
    )

    if report["blockers"]:
        print("[audit] BLOCKERS:")
        for item in report["blockers"]:
            print(f"  - {item}")
    if report["warnings"]:
        print("[audit] WARNINGS:")
        for item in report["warnings"]:
            print(f"  - {item}")

    summary = report.get("summary") or {}
    if summary:
        u = summary["users"]
        r = summary["repositories"]
        rv = summary["reviews_and_prs"]
        cc = summary["code_chunks"]
        bj = summary["background_jobs"]
        print(
            f"[audit] Users: total={u['total']} active={u['active']} roles={u['counts_by_role']}"
        )
        print(
            f"[audit] Repositories: total={r['total']} distinct_owners={r['distinct_legacy_owners']} "
            f"dup_github_ids={r['duplicate_github_repo_id_count']}"
        )
        print(
            f"[audit] Reviews: total={rv['reviews_total']} missing_repo_id={rv['reviews_missing_repository_id']} "
            f"unresolvable={rv['reviews_unresolvable_count']}"
        )
        print(
            f"[audit] CodeChunks: total={cc['total']} missing_repo_id={cc['missing_repository_id']} "
            f"ambiguous_or_orphaned={cc['ambiguous_or_orphaned_chunks']}"
        )
        print(
            f"[audit] BackgroundJobs: total={bj['total']} active={bj['active']} "
            f"missing_repo_id={bj['missing_repository_id']}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only Phase 1 pre-migration audit for multi-tenant RBAC readiness. "
            "Exits 0 when no blockers are found, or 2 when blockers exist."
        )
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Override DATABASE_URL from environment/.env.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print full audit report as JSON.",
    )
    parser.add_argument(
        "--warn-only",
        action="store_true",
        help="Exit 0 even if blockers are detected.",
    )
    args = parser.parse_args(argv)

    target_url = (args.database_url or settings.DATABASE_URL or "").strip()
    if not target_url:
        print("[audit] ERROR: DATABASE_URL is not configured.", file=sys.stderr)
        return 1

    try:
        report = run_readiness_audit(database_url=target_url)
    except Exception as exc:  # noqa: BLE001
        print(f"[audit] ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_human_report(report)

    if report["blockers"] and not args.warn_only:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
