"""add review memories table and repository memory_enabled

Revision ID: 5e1a8c4b9d22
Revises: 4d9f2b8e6c10
Create Date: 2026-12-11 10:20:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5e1a8c4b9d22"
down_revision: str | Sequence[str] | None = "4d9f2b8e6c10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add repositories.memory_enabled and create review_memories table."""
    op.add_column(
        "repositories",
        sa.Column(
            "memory_enabled",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.create_table(
        "review_memories",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("last_review_id", sa.Integer(), nullable=True),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column("category", sa.String(length=100), nullable=False),
        sa.Column("severity", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("recommendation", sa.Text(), nullable=True),
        sa.Column("evidence_snippet", sa.Text(), nullable=True),
        sa.Column("line", sa.Integer(), nullable=True),
        sa.Column("commit_sha", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        sa.Column("is_recurring", sa.Boolean(), nullable=False),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("embedding", sa.JSON(), nullable=True),
        sa.Column("embedding_model", sa.String(length=100), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["last_review_id"], ["reviews.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("repository_id", "fingerprint", name="uq_repo_memory_fingerprint"),
    )
    op.create_index(op.f("ix_review_memories_repository_id"), "review_memories", ["repository_id"], unique=False)
    op.create_index(op.f("ix_review_memories_last_review_id"), "review_memories", ["last_review_id"], unique=False)
    op.create_index(op.f("ix_review_memories_fingerprint"), "review_memories", ["fingerprint"], unique=False)
    op.create_index(op.f("ix_review_memories_file_path"), "review_memories", ["file_path"], unique=False)
    op.create_index(op.f("ix_review_memories_status"), "review_memories", ["status"], unique=False)
    op.create_index("ix_review_memories_repo_status", "review_memories", ["repository_id", "status"], unique=False)


def downgrade() -> None:
    """Drop review_memories table and repositories.memory_enabled column."""
    op.drop_index("ix_review_memories_repo_status", table_name="review_memories")
    op.drop_index(op.f("ix_review_memories_status"), table_name="review_memories")
    op.drop_index(op.f("ix_review_memories_file_path"), table_name="review_memories")
    op.drop_index(op.f("ix_review_memories_fingerprint"), table_name="review_memories")
    op.drop_index(op.f("ix_review_memories_last_review_id"), table_name="review_memories")
    op.drop_index(op.f("ix_review_memories_repository_id"), table_name="review_memories")
    op.drop_table("review_memories")
    op.drop_column("repositories", "memory_enabled")
