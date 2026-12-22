from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class BackgroundJob(Base):
    """Persistent metadata and lifecycle state for a Celery background job."""

    __tablename__ = "background_jobs"

    __table_args__ = (
        Index(
            "uq_active_background_job_dedup",
            "dedup_key",
            unique=True,
            sqlite_where=text("status IN ('PENDING', 'STARTED', 'PROGRESS', 'RETRY')"),
            postgresql_where=text("status IN ('PENDING', 'STARTED', 'PROGRESS', 'RETRY')"),
        ),
        Index(
            "ix_background_jobs_user_status_created",
            "user_id",
            "status",
            "created_at",
        ),
        Index(
            "ix_background_jobs_status_started",
            "status",
            "started_at",
        ),
        Index(
            "ix_background_jobs_org_repo_status",
            "organization_id",
            "repository_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    task_id: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=False,
    )

    task_type: Mapped[str] = mapped_column(
        String(50),
        index=True,
        nullable=False,
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    organization_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )

    repository_id: Mapped[int | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    pull_request_id: Mapped[int | None] = mapped_column(
        ForeignKey("pull_requests.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    review_id: Mapped[int | None] = mapped_column(
        ForeignKey("reviews.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    dedup_key: Mapped[str | None] = mapped_column(
        String(255),
        index=True,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        default="PENDING",
        index=True,
        nullable=False,
    )

    current_stage: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    progress: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    payload: Mapped[dict] = mapped_column(
        JSON,
        default=dict,
        nullable=False,
    )

    result: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    user = relationship("User")
    organization = relationship("Organization")
    repository = relationship("Repository")
    pull_request = relationship("PullRequest")
    review = relationship("Review")
