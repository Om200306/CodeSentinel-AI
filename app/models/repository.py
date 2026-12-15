from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class Repository(Base):
    """GitHub repository registered by a user."""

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
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    github_repo_id: Mapped[int] = mapped_column(
        BigInteger,
        index=True,
        nullable=False,
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)

    full_name: Mapped[str] = mapped_column(String(500), nullable=False)

    html_url: Mapped[str] = mapped_column(String(1000), nullable=False)

    memory_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=true(),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

    user = relationship(
        "User",
        back_populates="repositories",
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
