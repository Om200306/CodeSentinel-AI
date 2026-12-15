from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class Finding(Base):
    """Static analysis or AI-generated review finding."""

    __tablename__ = "findings"

    __table_args__ = (
        Index("ix_findings_review_severity", "review_id", "severity"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    review_id: Mapped[int] = mapped_column(
        ForeignKey("reviews.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    source: Mapped[str] = mapped_column(
        String(20),
        default="static",
        nullable=False,
    )

    tool: Mapped[str | None] = mapped_column(String(50), nullable=True)

    rule_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    file_path: Mapped[str] = mapped_column(String(1000), nullable=False)

    category: Mapped[str] = mapped_column(String(100), nullable=False)

    severity: Mapped[str] = mapped_column(String(50), nullable=False)

    title: Mapped[str] = mapped_column(String(500), nullable=False)

    description: Mapped[str] = mapped_column(Text, nullable=False)

    line: Mapped[int | None] = mapped_column(Integer, nullable=True)

    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    recommendation: Mapped[str | None] = mapped_column(Text, nullable=True)

    review = relationship(
        "Review",
        back_populates="findings",
    )
