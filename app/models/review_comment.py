from sqlalchemy import BigInteger, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class ReviewComment(Base):
    """Inline pull request review comment."""

    __tablename__ = "review_comments"

    id: Mapped[int] = mapped_column(primary_key=True)

    review_id: Mapped[int] = mapped_column(
        ForeignKey("reviews.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    file_path: Mapped[str] = mapped_column(String(1000), nullable=False)

    line: Mapped[int] = mapped_column(Integer, nullable=False)

    severity: Mapped[str] = mapped_column(String(50), nullable=False)

    body: Mapped[str] = mapped_column(Text, nullable=False)

    github_comment_id: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(50),
        default="draft",
        nullable=False,
    )

    review = relationship(
        "Review",
        back_populates="comments",
    )
