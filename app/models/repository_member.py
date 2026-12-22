from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

VALID_REPO_ROLES: tuple[str, ...] = ("owner", "developer", "viewer")


class RepositoryMember(Base):
    """Repository-scoped role assignment constrained within a single organization."""

    __tablename__ = "repository_members"

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "repository_id"],
            ["repositories.organization_id", "repositories.id"],
            ondelete="CASCADE",
            name="fk_repo_members_org_repo",
        ),
        ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["organization_members.organization_id", "organization_members.user_id"],
            ondelete="CASCADE",
            name="fk_repo_members_org_user",
        ),
        UniqueConstraint(
            "repository_id",
            "user_id",
            name="uq_repo_member",
        ),
        Index(
            "uq_repo_single_owner",
            "repository_id",
            unique=True,
            sqlite_where=text("role = 'owner'"),
            postgresql_where=text("role = 'owner'"),
        ),
        Index("ix_repo_members_user_org", "user_id", "organization_id"),
        Index("ix_repo_members_repo_role", "repository_id", "role"),
        CheckConstraint(
            "role IN ('owner', 'developer', 'viewer')",
            name="ck_repo_members_role",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    organization_id: Mapped[int] = mapped_column(
        index=True,
        nullable=False,
    )

    repository_id: Mapped[int] = mapped_column(
        index=True,
        nullable=False,
    )

    user_id: Mapped[int] = mapped_column(
        index=True,
        nullable=False,
    )

    role: Mapped[str] = mapped_column(String(20), nullable=False)

    assigned_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    repository = relationship(
        "Repository",
        foreign_keys=[repository_id],
        primaryjoin="RepositoryMember.repository_id == Repository.id",
        back_populates="members",
        overlaps="members",
    )

    user = relationship(
        "User",
        foreign_keys=[user_id],
        primaryjoin="RepositoryMember.user_id == User.id",
        back_populates="repository_memberships",
        overlaps="repository",
    )

    assigned_by_user = relationship(
        "User",
        foreign_keys=[assigned_by_user_id],
    )
