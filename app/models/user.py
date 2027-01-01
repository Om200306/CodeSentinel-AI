from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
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
VALID_ACCOUNT_STATUSES: tuple[str, ...] = (
    "pending_enrollment",
    "active",
    "suspended",
    "recovery_required",
)
VALID_AUTH_POLICIES: tuple[str, ...] = ("github_oauth", "passkey_only")


class User(Base):
    """Registered CodeSentinel user linked to a GitHub identity."""

    __tablename__ = "users"

    __table_args__ = (
        CheckConstraint(
            "platform_role IN ('super_admin', 'user')",
            name="ck_users_platform_role",
        ),
        CheckConstraint(
            "account_status IN ('pending_enrollment', 'active', 'suspended', 'recovery_required')",
            name="ck_users_account_status",
        ),
        CheckConstraint(
            "auth_policy IN ('github_oauth', 'passkey_only')",
            name="ck_users_auth_policy",
        ),
        Index(
            "uq_users_admin_email",
            text("lower(email)"),
            unique=True,
            sqlite_where=text("auth_policy = 'passkey_only' AND email IS NOT NULL"),
            postgresql_where=text("auth_policy = 'passkey_only' AND email IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    github_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        unique=True,
        index=True,
        nullable=True,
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

    account_status: Mapped[str] = mapped_column(
        String(30),
        default="active",
        server_default=text("'active'"),
        index=True,
        nullable=False,
    )

    auth_policy: Mapped[str] = mapped_column(
        String(30),
        default="github_oauth",
        server_default=text("'github_oauth'"),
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

    passkey_credentials = relationship(
        "PasskeyCredential",
        foreign_keys="[PasskeyCredential.user_id]",
        back_populates="user",
        cascade="all, delete-orphan",
    )

    verification_requests = relationship(
        "AdminVerificationRequest",
        foreign_keys="[AdminVerificationRequest.target_user_id]",
        back_populates="target_user",
        cascade="all, delete-orphan",
    )
