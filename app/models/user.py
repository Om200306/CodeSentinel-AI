from datetime import UTC, datetime

from sqlalchemy import BigInteger, Boolean, DateTime, String, Text, text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

VALID_USER_ROLES: tuple[str, ...] = ("admin", "developer", "viewer")


class User(Base):
    """Registered CodeSentinel user linked to a GitHub identity."""

    __tablename__ = "users"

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
        back_populates="user",
        cascade="all, delete-orphan",
    )

    sessions = relationship(
        "AuthSession",
        back_populates="user",
        cascade="all, delete-orphan",
    )
