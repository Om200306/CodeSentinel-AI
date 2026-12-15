from datetime import UTC, datetime

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class Review(Base):
    """Completed or published code review for a pull request or repository."""

    __tablename__ = "reviews"

    __table_args__ = (
        Index("ix_reviews_repo_created", "repository_id", "created_at"),
        Index("ix_reviews_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    pull_request_id: Mapped[int | None] = mapped_column(
        ForeignKey("pull_requests.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )

    repository_id: Mapped[int | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )

    review_type: Mapped[str] = mapped_column(
        String(30),
        default="pull_request",
        nullable=False,
    )

    branch: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    head_sha: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(
        String(50),
        default="completed",
        nullable=False,
    )

    overall_risk: Mapped[str] = mapped_column(
        String(50),
        default="unknown",
        nullable=False,
    )

    summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    report: Mapped[dict] = mapped_column(
        JSON,
        default=dict,
        nullable=False,
    )

    github_review_id: Mapped[int | None] = mapped_column(
        BigInteger,
        index=True,
        nullable=True,
    )

    github_review_url: Mapped[str | None] = mapped_column(
        String(1000),
        nullable=True,
    )

    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    pull_request = relationship(
        "PullRequest",
        back_populates="reviews",
    )

    repository = relationship("Repository")

    findings = relationship(
        "Finding",
        back_populates="review",
        cascade="all, delete-orphan",
    )

    comments = relationship(
        "ReviewComment",
        back_populates="review",
        cascade="all, delete-orphan",
    )

    test_executions = relationship(
        "TestExecution",
        back_populates="review",
        cascade="all, delete-orphan",
    )
