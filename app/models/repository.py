from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

VALID_REPOSITORY_STATUSES: tuple[str, ...] = ("active", "archived", "disconnected")


class Repository(Base):
    """GitHub repository registered under a user (legacy) or organization (multi-tenant)."""

    __tablename__ = "repositories"

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "full_name",
            name="uq_user_repository",
        ),
        UniqueConstraint(
            "user_id",
            "github_repo_id",
            name="uq_user_github_repo",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_repo_org_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_members.organization_id", "organization_members.user_id"],
            ondelete="RESTRICT",
            name="fk_repositories_org_owner",
        ),
        Index("ix_repositories_org_status", "organization_id", "status"),
        CheckConstraint(
            "status IN ('active', 'archived', 'disconnected')",
            name="ck_repositories_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )

    organization_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )

    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )

    github_installation_id: Mapped[int | None] = mapped_column(
        ForeignKey("github_installations.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    github_repo_id: Mapped[int] = mapped_column(
        BigInteger,
        index=True,
        nullable=False,
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)

    full_name: Mapped[str] = mapped_column(String(500), nullable=False)

    html_url: Mapped[str] = mapped_column(String(1000), nullable=False)

    is_private: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )

    memory_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        default="active",
        server_default=text("'active'"),
        index=True,
        nullable=False,
    )

    settings: Mapped[dict] = mapped_column(
        JSON,
        default=dict,
        nullable=False,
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

    user = relationship(
        "User",
        foreign_keys=[user_id],
        back_populates="repositories",
    )

    owner_user = relationship(
        "User",
        foreign_keys=[owner_user_id],
    )

    organization = relationship(
        "Organization",
        back_populates="repositories",
    )

    github_installation = relationship(
        "GitHubInstallation",
        back_populates="repositories",
    )

    members = relationship(
        "RepositoryMember",
        foreign_keys="[RepositoryMember.repository_id]",
        primaryjoin="Repository.id == RepositoryMember.repository_id",
        back_populates="repository",
        cascade="all, delete-orphan",
        overlaps="repository_memberships,user",
    )

    invitations = relationship(
        "Invitation",
        foreign_keys="[Invitation.repository_id]",
        primaryjoin="Repository.id == Invitation.repository_id",
        back_populates="repository",
        cascade="all, delete-orphan",
        overlaps="organization,invitations",
    )

    pull_requests = relationship(
        "PullRequest",
        back_populates="repository",
        cascade="all, delete-orphan",
    )

    review_memories = relationship(
        "ReviewMemory",
        back_populates="repository",
        cascade="all, delete-orphan",
    )
