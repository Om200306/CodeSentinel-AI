from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

VALID_ADMIN_VERIFICATION_TYPES: tuple[str, ...] = (
    "CREATE_SUPER_ADMIN",
    "CREATE_ORGANIZATION_ADMIN",
    "REGISTER_PASSKEY",
    "REPLACE_PASSKEY",
    "ACCOUNT_RECOVERY",
)

VALID_ADMIN_VERIFICATION_STATUSES: tuple[str, ...] = (
    "PENDING",
    "APPROVED",
    "ENROLLMENT_IN_PROGRESS",
    "CONSUMED",
    "REJECTED",
    "EXPIRED",
    "REVOKED",
)

VALID_EMAIL_DELIVERY_STATUSES: tuple[str, ...] = (
    "queued",
    "sent",
    "failed",
)

ACTIVE_VERIFICATION_STATUSES: tuple[str, ...] = (
    "PENDING",
    "APPROVED",
    "ENROLLMENT_IN_PROGRESS",
)


class AdminVerificationRequest(Base):
    """Centralized email-approved request governing Admin creation and passkey enrollment."""

    __tablename__ = "admin_verification_requests"

    __table_args__ = (
        CheckConstraint(
            "request_type IN ('CREATE_SUPER_ADMIN', 'CREATE_ORGANIZATION_ADMIN', "
            "'REGISTER_PASSKEY', 'REPLACE_PASSKEY', 'ACCOUNT_RECOVERY')",
            name="ck_avr_request_type",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'ENROLLMENT_IN_PROGRESS', "
            "'CONSUMED', 'REJECTED', 'EXPIRED', 'REVOKED')",
            name="ck_avr_status",
        ),
        CheckConstraint(
            "email_delivery_status IN ('queued', 'sent', 'failed')",
            name="ck_avr_email_delivery_status",
        ),
        CheckConstraint(
            "request_type != 'CREATE_ORGANIZATION_ADMIN' OR organization_id IS NOT NULL",
            name="ck_avr_org_required",
        ),
        Index(
            "uq_avr_active_user_type",
            "target_user_id",
            "request_type",
            unique=True,
            sqlite_where=text("status IN ('PENDING', 'APPROVED', 'ENROLLMENT_IN_PROGRESS')"),
            postgresql_where=text("status IN ('PENDING', 'APPROVED', 'ENROLLMENT_IN_PROGRESS')"),
        ),
        Index("ix_avr_status_expires", "status", "expires_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )

    target_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    requested_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    organization_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )

    request_type: Mapped[str] = mapped_column(
        String(40),
        index=True,
        nullable=False,
    )

    requested_role: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    token_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )

    enrollment_session_binding: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    replace_credential_id: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )

    credential_name: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(30),
        default="PENDING",
        server_default=text("'PENDING'"),
        index=True,
        nullable=False,
    )

    email_delivery_status: Mapped[str] = mapped_column(
        String(20),
        default="queued",
        server_default=text("'queued'"),
        nullable=False,
    )

    email_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    email_attempts: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default=text("0"),
        nullable=False,
    )

    approver_ip: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    approver_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    decision_note: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )

    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    rejected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    request_ip: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    target_user = relationship(
        "User",
        foreign_keys=[target_user_id],
        back_populates="verification_requests",
    )

    requested_by_user = relationship(
        "User",
        foreign_keys=[requested_by_user_id],
    )

    approver_user = relationship(
        "User",
        foreign_keys=[approver_user_id],
    )

    organization = relationship(
        "Organization",
        foreign_keys=[organization_id],
    )
