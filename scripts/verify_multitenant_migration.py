#!/usr/bin/env python3
"""Read-only Phase 14 post-migration data integrity and backward-compatibility verifier."""

from __future__ import annotations

import argparse
import json
import sys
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
    Invitation,
    Organization,
    OrganizationMember,
    PullRequest,
    Repository,
    RepositoryMember,
    Review,
    ReviewMemory,
    User,
)


def _check_alembic_head(engine: Engine, database_url: str) -> dict[str, Any]:
    alembic_ini = ROOT_DIR / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(ROOT_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    script = ScriptDirectory.from_config(cfg)
    heads = list(script.get_heads())
    db_revisions: list[str] = []
    if inspect(engine).has_table("alembic_version"):
        with engine.connect() as conn:
            db_revisions = [
                str(r)
                for r in conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            ]
    return {
        "script_heads": heads,
        "database_revisions": db_revisions,
        "at_single_head": bool(len(heads) == 1 and db_revisions == heads),
    }


def verify_migrated_database(
    *,
    database_url: str | None = None,
    require_alembic_head: bool = True,
) -> dict[str, Any]:
    """Verify multi-tenant schema, backfill integrity, and legacy compatibility."""
    resolved_url = (database_url or settings.DATABASE_URL).strip()
    engine = create_engine(resolved_url)
    try:
        alembic_info = _check_alembic_head(engine, resolved_url)
        inspector = inspect(engine)
        required_tables = {
            "users",
            "organizations",
            "organization_members",
            "repositories",
            "repository_members",
            "invitations",
            "github_installations",
            "audit_logs",
            "auth_sessions",
            "background_jobs",
            "reviews",
            "code_chunks",
            "review_memories",
        }
        present_tables = set(inspector.get_table_names())
        missing_tables = sorted(required_tables - present_tables)

        failures: list[str] = []
        warnings: list[str] = []
        if require_alembic_head and not alembic_info["at_single_head"]:
            failures.append(
                f"Alembic revision {alembic_info['database_revisions']} != head {alembic_info['script_heads']}."
            )
        if missing_tables:
            failures.append(f"Missing required tables: {', '.join(missing_tables)}")

        metrics: dict[str, Any] = {}
        if not missing_tables:
            with Session(engine) as db:
                escalated_non_admins = int(
                    db.scalar(
                        select(func.count(User.id)).where(
                            User.role != "admin",
                            User.platform_role == "super_admin",
                        )
                    )
                    or 0
                )
                if escalated_non_admins > 0:
                    failures.append(
                        f"{escalated_non_admins} non-admin user(s) unexpectedly hold platform_role='super_admin'."
                    )

                repos = list(db.scalars(select(Repository)).all())
                repos_missing_org = [r.id for r in repos if r.organization_id is None]
                repos_missing_owner = [r.id for r in repos if r.owner_user_id is None]
                if repos_missing_org:
                    warnings.append(
                        f"{len(repos_missing_org)} repository record(s) still lack organization_id (e.g. unowned legacy repos)."
                    )
                if repos_missing_owner:
                    warnings.append(
                        f"{len(repos_missing_owner)} repository record(s) lack owner_user_id."
                    )

                owner_rows = db.execute(
                    select(RepositoryMember.repository_id, func.count(RepositoryMember.id))
                    .where(RepositoryMember.role == "owner")
                    .group_by(RepositoryMember.repository_id)
                ).all()
                owner_count_map = {int(rid): int(cnt) for rid, cnt in owner_rows}

                bad_owner_cardinality: list[int] = []
                mismatched_owner_member: list[int] = []
                for repo in repos:
                    if repo.organization_id is None or repo.owner_user_id is None:
                        continue
                    if repo.status == "disconnected":
                        continue
                    if owner_count_map.get(repo.id, 0) != 1:
                        bad_owner_cardinality.append(repo.id)
                    owner_member = db.scalar(
                        select(RepositoryMember).where(
                            RepositoryMember.repository_id == repo.id,
                            RepositoryMember.user_id == repo.owner_user_id,
                            RepositoryMember.role == "owner",
                        )
                    )
                    if owner_member is None or owner_member.organization_id != repo.organization_id:
                        mismatched_owner_member.append(repo.id)
                    org_member = db.scalar(
                        select(OrganizationMember).where(
                            OrganizationMember.organization_id == repo.organization_id,
                            OrganizationMember.user_id == repo.owner_user_id,
                            OrganizationMember.status == "active",
                        )
                    )
                    if org_member is None:
                        mismatched_owner_member.append(repo.id)

                if bad_owner_cardinality:
                    failures.append(
                        f"Repositories without exactly 1 owner membership: {bad_owner_cardinality}"
                    )
                if mismatched_owner_member:
                    failures.append(
                        f"Repositories with mismatched owner/org membership: {sorted(set(mismatched_owner_member))}"
                    )

                cross_org_members = int(
                    db.scalar(
                        select(func.count(RepositoryMember.id))
                        .join(Repository, Repository.id == RepositoryMember.repository_id)
                        .where(RepositoryMember.organization_id != Repository.organization_id)
                    )
                    or 0
                )
                if cross_org_members > 0:
                    failures.append(f"Found {cross_org_members} cross-organization RepositoryMember rows.")

                cross_org_invites = int(
                    db.scalar(
                        select(func.count(Invitation.id))
                        .join(Repository, Repository.id == Invitation.repository_id)
                        .where(Invitation.organization_id != Repository.organization_id)
                    )
                    or 0
                )
                if cross_org_invites > 0:
                    failures.append(f"Found {cross_org_invites} cross-organization Invitation rows.")

                unlinked_pr_reviews = int(
                    db.scalar(
                        select(func.count(Review.id)).where(
                            Review.pull_request_id.is_not(None),
                            Review.repository_id.is_(None),
                        )
                    )
                    or 0
                )
                if unlinked_pr_reviews > 0:
                    failures.append(f"Found {unlinked_pr_reviews} PR reviews missing repository_id.")

                mismatched_jobs = int(
                    db.scalar(
                        select(func.count(BackgroundJob.id))
                        .join(Repository, Repository.id == BackgroundJob.repository_id)
                        .where(
                            Repository.organization_id.is_not(None),
                            (BackgroundJob.organization_id.is_(None))
                            | (BackgroundJob.organization_id != Repository.organization_id),
                        )
                    )
                    or 0
                )
                if mismatched_jobs > 0:
                    failures.append(f"Found {mismatched_jobs} BackgroundJob rows with missing/mismatched organization_id.")

                metrics = {
                    "users": int(db.scalar(select(func.count(User.id))) or 0),
                    "organizations": int(db.scalar(select(func.count(Organization.id))) or 0),
                    "organization_members": int(db.scalar(select(func.count(OrganizationMember.id))) or 0),
                    "repositories": len(repos),
                    "repository_members": int(db.scalar(select(func.count(RepositoryMember.id))) or 0),
                    "pull_requests": int(db.scalar(select(func.count(PullRequest.id))) or 0),
                    "reviews": int(db.scalar(select(func.count(Review.id))) or 0),
                    "code_chunks": int(db.scalar(select(func.count(CodeChunk.id))) or 0),
                    "review_memories": int(db.scalar(select(func.count(ReviewMemory.id))) or 0),
                    "background_jobs": int(db.scalar(select(func.count(BackgroundJob.id))) or 0),
                    "auth_sessions": int(db.scalar(select(func.count(AuthSession.id))) or 0),
                }

        return {
            "checked_at": datetime.now(UTC).isoformat(),
            "verification_status": "passed" if not failures else "failed",
            "alembic": alembic_info,
            "missing_tables": missing_tables,
            "legacy_pat_fallback_disabled": not bool(settings.ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK),
            "failures": failures,
            "warnings": warnings,
            "record_counts": metrics,
        }
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Phase 14 post-migration data integrity and backward compatibility."
    )
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--skip-alembic-head-check", action="store_true")
    args = parser.parse_args(argv)
    report = verify_migrated_database(
        database_url=args.database_url,
        require_alembic_head=not args.skip_alembic_head_check,
    )
    print(json.dumps(report, indent=2))
    return 0 if report["verification_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
