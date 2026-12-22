from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

VALID_ORG_MEMBER_ROLES: tuple[str, ...] = ("member", "org_admin")
VALID_ORG_MEMBER_STATUSES: tuple[str, ...] = ("active", "suspended")


class OrganizationMember(Base):
    """Membership linking a user to an organization."""

    __tablename__ = "organization_members"

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "user_id",
            name="uq_org_member",
        ),
        Index("ix_org_members_user_status", "user_id", "status"),
        CheckConstraint(
            "role IN ('member', 'org_admin')",
            name="ck_org_members_role",
        ),
        CheckConstraint(
            "status IN ('active', 'suspended')",
            name="ck_org_members_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    role: Mapped[str] = mapped_column(
        String(20),
        default="member",
        server_default=text("'member'"),
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        default="active",
        server_default=text("'active'"),
        nullable=False,
    )

    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    organization = relationship(
        "Organization",
        back_populates="members",
    )

    user = relationship(
        "User",
        back_populates="organization_memberships",
    )
