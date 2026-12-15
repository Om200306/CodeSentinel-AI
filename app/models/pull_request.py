from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class PullRequest(Base):
    """GitHub pull request tracked under a registered repository."""

    __tablename__ = "pull_requests"

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "number",
            name="uq_repository_pr_number",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    repository_id: Mapped[int] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    number: Mapped[int] = mapped_column(Integer, nullable=False)

    title: Mapped[str] = mapped_column(String(500), nullable=False)

    state: Mapped[str] = mapped_column(String(50), nullable=False)

    base_branch: Mapped[str] = mapped_column(String(255), nullable=False)

    head_branch: Mapped[str] = mapped_column(String(255), nullable=False)

    head_sha: Mapped[str] = mapped_column(String(64), nullable=False)

    html_url: Mapped[str] = mapped_column(String(1000), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    repository = relationship(
        "Repository",
        back_populates="pull_requests",
    )

    reviews = relationship(
        "Review",
        back_populates="pull_request",
        cascade="all, delete-orphan",
    )
