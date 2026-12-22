from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class CodeChunk(Base):
    """Indexed repository code chunk with metadata and cached embedding vector."""

    __tablename__ = "code_chunks"

    __table_args__ = (
        Index("ix_code_chunks_repo_commit", "repository_name", "commit_sha"),
        Index(
            "ix_code_chunks_repo_commit_file",
            "repository_name",
            "commit_sha",
            "file_path",
        ),
        Index("ix_code_chunks_repo_id_commit", "repository_id", "commit_sha"),
        Index(
            "ix_code_chunks_repo_id_commit_file",
            "repository_id",
            "commit_sha",
            "file_path",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    repository_id: Mapped[int | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )

    repository_name: Mapped[str] = mapped_column(
        String(500),
        index=True,
        nullable=False,
    )

    branch: Mapped[str] = mapped_column(String(255), nullable=False)

    commit_sha: Mapped[str] = mapped_column(
        String(64),
        index=True,
        nullable=False,
    )

    file_path: Mapped[str] = mapped_column(
        String(1000),
        index=True,
        nullable=False,
    )

    language: Mapped[str] = mapped_column(String(50), nullable=False)

    class_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    function_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    start_line: Mapped[int] = mapped_column(Integer, nullable=False)

    end_line: Mapped[int] = mapped_column(Integer, nullable=False)

    content_hash: Mapped[str] = mapped_column(
        String(64),
        index=True,
        nullable=False,
    )

    content: Mapped[str] = mapped_column(Text, nullable=False)

    embedding: Mapped[list[float]] = mapped_column(JSON, nullable=False)

    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
