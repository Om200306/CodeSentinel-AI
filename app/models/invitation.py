from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

VALID_INVITATION_ROLES: tuple[str, ...] = ("developer", "viewer")
VALID_INVITATION_STATUSES: tuple[str, ...] = (
    "pending",
    "accepted",
    "cancelled",
    "expired",
)


class Invitation(Base):
    """Single-use cryptographic invitation to join a repository within an organization."""

    __tablename__ = "invitations"

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "repository_id"],
            ["repositories.organization_id", "repositories.id"],
            ondelete="CASCADE",
            name="fk_invitations_org_repo",
        ),
        Index(
            "uq_pending_invite_github",
            "repository_id",
            text("lower(invited_github_username)"),
            unique=True,
            sqlite_where=text("status = 'pending' AND invited_github_username IS NOT NULL"),
            postgresql_where=text("status = 'pending' AND invited_github_username IS NOT NULL"),
        ),
        Index(
            "uq_pending_invite_email",
            "repository_id",
            text("lower(invited_email)"),
            unique=True,
            sqlite_where=text("status = 'pending' AND invited_email IS NOT NULL"),
            postgresql_where=text("status = 'pending' AND invited_email IS NOT NULL"),
        ),
        CheckConstraint(
            "role IN ('developer', 'viewer')",
            name="ck_invitations_role",
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'cancelled', 'expired')",
            name="ck_invitations_status",
        ),
        CheckConstraint(
            "invited_github_username IS NOT NULL OR invited_email IS NOT NULL",
            name="ck_invitations_target_present",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    repository_id: Mapped[int] = mapped_column(
        index=True,
        nullable=False,
    )

    role: Mapped[str] = mapped_column(String(20), nullable=False)

    invited_github_username: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    invited_github_user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        index=True,
        nullable=True,
    )

    invited_email: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    token_hash: Mapped[str] = mapped_column(
        String(128),
        unique=True,
        index=True,
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        default="pending",
        server_default=text("'pending'"),
        index=True,
        nullable=False,
    )

    invited_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    accepted_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )

    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    organization = relationship(
        "Organization",
        back_populates="invitations",
    )

    repository = relationship(
        "Repository",
        foreign_keys=[repository_id],
        primaryjoin="Invitation.repository_id == Repository.id",
        back_populates="invitations",
        overlaps="organization,invitations",
    )

    invited_by_user = relationship(
        "User",
        foreign_keys=[invited_by_user_id],
    )

    accepted_by_user = relationship(
        "User",
        foreign_keys=[accepted_by_user_id],
    )
