"""add production query and job-recovery indexes

Revision ID: 7a3c5e9b1d40
Revises: 6f2b9d1c8e30
Create Date: 2026-12-12 10:15:00.000000

"""
from collections.abc import Sequence

from alembic import op

revision: str = "7a3c5e9b1d40"
down_revision: str | Sequence[str] | None = "6f2b9d1c8e30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add composite indexes for review history, findings, and stuck-job sweeps."""
    op.create_index(
        "ix_reviews_repo_created",
        "reviews",
        ["repository_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_reviews_status_created",
        "reviews",
        ["status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_findings_review_severity",
        "findings",
        ["review_id", "severity"],
        unique=False,
    )
    op.create_index(
        "ix_background_jobs_user_status_created",
        "background_jobs",
        ["user_id", "status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_background_jobs_status_started",
        "background_jobs",
        ["status", "started_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop production composite indexes."""
    op.drop_index("ix_background_jobs_status_started", table_name="background_jobs")
    op.drop_index("ix_background_jobs_user_status_created", table_name="background_jobs")
    op.drop_index("ix_findings_review_severity", table_name="findings")
    op.drop_index("ix_reviews_status_created", table_name="reviews")
    op.drop_index("ix_reviews_repo_created", table_name="reviews")
