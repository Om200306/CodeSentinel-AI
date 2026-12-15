from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class TestExecution(Base):

    __tablename__ = "test_executions"

    id: Mapped[int] = mapped_column(primary_key=True)

    review_id: Mapped[int] = mapped_column(
        ForeignKey("reviews.id", ondelete="CASCADE"),
        index=True
    )

    framework: Mapped[str] = mapped_column(String(100))

    status: Mapped[str] = mapped_column(String(50))

    duration_seconds: Mapped[float | None] = mapped_column(Float)

    results: Mapped[dict] = mapped_column(
        JSON,
        default=dict
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC)
    )

    review = relationship(
        "Review",
        back_populates="test_executions"
    )
