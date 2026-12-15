"""add code chunks table

Revision ID: 4d9f2b8e6c10
Revises: 3c8e1a9d4f21
Create Date: 2026-12-11 10:10:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4d9f2b8e6c10"
down_revision: str | Sequence[str] | None = "3c8e1a9d4f21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create code_chunks table for commit-isolated RAG retrieval."""
    op.create_table(
        "code_chunks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=True),
        sa.Column("repository_name", sa.String(length=500), nullable=False),
        sa.Column("branch", sa.String(length=255), nullable=False),
        sa.Column("commit_sha", sa.String(length=64), nullable=False),
        sa.Column("file_path", sa.String(length=1000), nullable=False),
        sa.Column("language", sa.String(length=50), nullable=False),
        sa.Column("class_name", sa.String(length=255), nullable=True),
        sa.Column("function_name", sa.String(length=255), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", sa.JSON(), nullable=False),
        sa.Column("embedding_model", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_code_chunks_repository_id"), "code_chunks", ["repository_id"], unique=False)
    op.create_index(op.f("ix_code_chunks_repository_name"), "code_chunks", ["repository_name"], unique=False)
    op.create_index(op.f("ix_code_chunks_commit_sha"), "code_chunks", ["commit_sha"], unique=False)
    op.create_index(op.f("ix_code_chunks_file_path"), "code_chunks", ["file_path"], unique=False)
    op.create_index(op.f("ix_code_chunks_content_hash"), "code_chunks", ["content_hash"], unique=False)
    op.create_index("ix_code_chunks_repo_commit", "code_chunks", ["repository_name", "commit_sha"], unique=False)
    op.create_index(
        "ix_code_chunks_repo_commit_file",
        "code_chunks",
        ["repository_name", "commit_sha", "file_path"],
        unique=False,
    )


def downgrade() -> None:
    """Drop code_chunks table."""
    op.drop_index("ix_code_chunks_repo_commit_file", table_name="code_chunks")
    op.drop_index("ix_code_chunks_repo_commit", table_name="code_chunks")
    op.drop_index(op.f("ix_code_chunks_content_hash"), table_name="code_chunks")
    op.drop_index(op.f("ix_code_chunks_file_path"), table_name="code_chunks")
    op.drop_index(op.f("ix_code_chunks_commit_sha"), table_name="code_chunks")
    op.drop_index(op.f("ix_code_chunks_repository_name"), table_name="code_chunks")
    op.drop_index(op.f("ix_code_chunks_repository_id"), table_name="code_chunks")
    op.drop_table("code_chunks")
