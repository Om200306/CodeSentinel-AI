from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class ReviewMemory(Base):
    """Persistent repository-scoped finding and recommendation memory."""

    __tablename__ = "review_memories"

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "fingerprint",
            name="uq_repo_memory_fingerprint",
        ),
        Index(
            "ix_review_memories_repo_status",
            "repository_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    repository_id: Mapped[int] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    last_review_id: Mapped[int | None] = mapped_column(
        ForeignKey("reviews.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    fingerprint: Mapped[str] = mapped_column(
        String(64),
        index=True,
        nullable=False,
    )

    file_path: Mapped[str] = mapped_column(
        String(1000),
        index=True,
        nullable=False,
    )

    category: Mapped[str] = mapped_column(String(100), nullable=False)

    severity: Mapped[str] = mapped_column(String(50), nullable=False)

    title: Mapped[str] = mapped_column(String(500), nullable=False)

    description: Mapped[str] = mapped_column(Text, nullable=False)

    recommendation: Mapped[str | None] = mapped_column(Text, nullable=True)

    evidence_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)

    line: Mapped[int | None] = mapped_column(Integer, nullable=True)

    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)

    status: Mapped[str] = mapped_column(
        String(30),
        default="open",
        index=True,
        nullable=False,
    )

    occurrence_count: Mapped[int] = mapped_column(
        Integer,
        default=1,
        nullable=False,
    )

    is_recurring: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )

    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)

    embedding_model: Mapped[str | None] = mapped_column(String(100), nullable=True)

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    last_seen_at: Mapped[datetime] = mapped_column(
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
        back_populates="review_memories",
    )
