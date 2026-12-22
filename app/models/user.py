from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    String,
    Text,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

VALID_USER_ROLES: tuple[str, ...] = ("admin", "developer", "viewer")
VALID_PLATFORM_ROLES: tuple[str, ...] = ("super_admin", "user")


class User(Base):
    """Registered CodeSentinel user linked to a GitHub identity."""

    __tablename__ = "users"

    __table_args__ = (
        CheckConstraint(
            "platform_role IN ('super_admin', 'user')",
            name="ck_users_platform_role",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    github_user_id: Mapped[int] = mapped_column(
        BigInteger,
        unique=True,
        index=True,
        nullable=False,
    )

    username: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    email: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    email_verified: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )

    avatar_url: Mapped[str | None] = mapped_column(
        String(1000),
        nullable=True,
    )

    role: Mapped[str] = mapped_column(
        String(20),
        default="developer",
        server_default=text("'developer'"),
        index=True,
        nullable=False,
    )

    platform_role: Mapped[str] = mapped_column(
        String(20),
        default="user",
        server_default=text("'user'"),
        index=True,
        nullable=False,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )

    encrypted_github_token: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    repositories = relationship(
        "Repository",
        foreign_keys="[Repository.user_id]",
        back_populates="user",
        cascade="all, delete-orphan",
    )

    created_organizations = relationship(
        "Organization",
        foreign_keys="[Organization.created_by_user_id]",
        back_populates="created_by_user",
    )

    organization_memberships = relationship(
        "OrganizationMember",
        back_populates="user",
        cascade="all, delete-orphan",
    )

    repository_memberships = relationship(
        "RepositoryMember",
        foreign_keys="[RepositoryMember.user_id]",
        primaryjoin="User.id == RepositoryMember.user_id",
        back_populates="user",
        cascade="all, delete-orphan",
        overlaps="repository",
    )

    sessions = relationship(
        "AuthSession",
        back_populates="user",
        cascade="all, delete-orphan",
    )
