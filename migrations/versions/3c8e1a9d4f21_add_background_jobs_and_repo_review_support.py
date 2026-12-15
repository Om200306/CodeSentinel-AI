"""add background jobs and repo review support

Revision ID: 3c8e1a9d4f21
Revises: 2a9d4e7f1b03
Create Date: 2026-12-10 17:22:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c8e1a9d4f21"
down_revision: str | Sequence[str] | None = "2a9d4e7f1b03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add background_jobs table and repository-level review columns on reviews."""
    op.alter_column(
        "reviews",
        "pull_request_id",
        existing_type=sa.Integer(),
        nullable=True,
    )
    op.add_column(
        "reviews",
        sa.Column("repository_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "reviews",
        sa.Column(
            "review_type",
            sa.String(length=30),
            nullable=False,
            server_default="pull_request",
        ),
    )
    op.alter_column("reviews", "review_type", server_default=None)
    op.add_column(
        "reviews",
        sa.Column("branch", sa.String(length=255), nullable=True),
    )
    op.create_index(
        op.f("ix_reviews_repository_id"),
        "reviews",
        ["repository_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_reviews_repository_id_repositories",
        "reviews",
        "repositories",
        ["repository_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.create_table(
        "background_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.String(length=255), nullable=False),
        sa.Column("task_type", sa.String(length=50), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=True),
        sa.Column("pull_request_id", sa.Integer(), nullable=True),
        sa.Column("review_id", sa.Integer(), nullable=True),
        sa.Column("dedup_key", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("current_stage", sa.String(length=120), nullable=True),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["pull_request_id"], ["pull_requests.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["review_id"], ["reviews.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_background_jobs_task_id"),
        "background_jobs",
        ["task_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_background_jobs_task_type"),
        "background_jobs",
        ["task_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_background_jobs_user_id"),
        "background_jobs",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_background_jobs_repository_id"),
        "background_jobs",
        ["repository_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_background_jobs_pull_request_id"),
        "background_jobs",
        ["pull_request_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_background_jobs_review_id"),
        "background_jobs",
        ["review_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_background_jobs_dedup_key"),
        "background_jobs",
        ["dedup_key"],
        unique=False,
    )
    op.create_index(
        op.f("ix_background_jobs_status"),
        "background_jobs",
        ["status"],
        unique=False,
    )
    op.create_index(
        "uq_active_background_job_dedup",
        "background_jobs",
        ["dedup_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'STARTED', 'PROGRESS', 'RETRY')"),
    )


def downgrade() -> None:
    """Drop background_jobs table and revert reviews repository-review columns."""
    op.drop_index(
        "uq_active_background_job_dedup",
        table_name="background_jobs",
        postgresql_where=sa.text("status IN ('PENDING', 'STARTED', 'PROGRESS', 'RETRY')"),
    )
    op.drop_index(op.f("ix_background_jobs_status"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_dedup_key"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_review_id"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_pull_request_id"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_repository_id"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_user_id"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_task_type"), table_name="background_jobs")
    op.drop_index(op.f("ix_background_jobs_task_id"), table_name="background_jobs")
    op.drop_table("background_jobs")

    op.drop_constraint("fk_reviews_repository_id_repositories", "reviews", type_="foreignkey")
    op.drop_index(op.f("ix_reviews_repository_id"), table_name="reviews")
    op.drop_column("reviews", "branch")
    op.drop_column("reviews", "review_type")
    op.drop_column("reviews", "repository_id")
    op.alter_column(
        "reviews",
        "pull_request_id",
        existing_type=sa.Integer(),
        nullable=False,
    )
