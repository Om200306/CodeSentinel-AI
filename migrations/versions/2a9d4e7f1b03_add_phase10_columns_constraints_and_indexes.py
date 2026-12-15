"""add phase10 columns constraints and indexes

Revision ID: 2a9d4e7f1b03
Revises: 0fc8f7dd4fa0
Create Date: 2026-12-10 11:45:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2a9d4e7f1b03"
down_revision: str | Sequence[str] | None = "0fc8f7dd4fa0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema with missing Phase 10 columns, constraints, and indexes."""
    op.alter_column(
        "users",
        "github_user_id",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )

    op.alter_column(
        "repositories",
        "github_repo_id",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )
    op.add_column(
        "repositories",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.alter_column("repositories", "created_at", server_default=None)
    op.create_index(
        op.f("ix_repositories_user_id"),
        "repositories",
        ["user_id"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_user_github_repo",
        "repositories",
        ["user_id", "github_repo_id"],
    )

    op.add_column(
        "pull_requests",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.alter_column("pull_requests", "created_at", server_default=None)
    op.create_index(
        op.f("ix_pull_requests_repository_id"),
        "pull_requests",
        ["repository_id"],
        unique=False,
    )

    op.add_column(
        "reviews",
        sa.Column("github_review_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "reviews",
        sa.Column("github_review_url", sa.String(length=1000), nullable=True),
    )
    op.add_column(
        "reviews",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f("ix_reviews_pull_request_id"),
        "reviews",
        ["pull_request_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_reviews_github_review_id"),
        "reviews",
        ["github_review_id"],
        unique=False,
    )

    op.add_column(
        "findings",
        sa.Column(
            "source",
            sa.String(length=20),
            nullable=False,
            server_default="static",
        ),
    )
    op.alter_column("findings", "source", server_default=None)
    op.add_column(
        "findings",
        sa.Column("tool", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "findings",
        sa.Column("rule_id", sa.String(length=255), nullable=True),
    )

    op.alter_column(
        "review_comments",
        "github_comment_id",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=True,
    )


def downgrade() -> None:
    """Revert Phase 10 schema additions."""
    op.alter_column(
        "review_comments",
        "github_comment_id",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=True,
    )

    op.drop_column("findings", "rule_id")
    op.drop_column("findings", "tool")
    op.drop_column("findings", "source")

    op.drop_index(op.f("ix_reviews_github_review_id"), table_name="reviews")
    op.drop_index(op.f("ix_reviews_pull_request_id"), table_name="reviews")
    op.drop_column("reviews", "published_at")
    op.drop_column("reviews", "github_review_url")
    op.drop_column("reviews", "github_review_id")

    op.drop_index(
        op.f("ix_pull_requests_repository_id"),
        table_name="pull_requests",
    )
    op.drop_column("pull_requests", "created_at")

    op.drop_constraint("uq_user_github_repo", "repositories", type_="unique")
    op.drop_index(op.f("ix_repositories_user_id"), table_name="repositories")
    op.drop_column("repositories", "created_at")
    op.alter_column(
        "repositories",
        "github_repo_id",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )

    op.alter_column(
        "users",
        "github_user_id",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )
