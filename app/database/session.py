from collections.abc import Iterator
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings

DATABASE_URL = settings.DATABASE_URL

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not configured")


def build_engine_kwargs(database_url: str) -> dict[str, Any]:
    """Build SQLAlchemy engine kwargs tuned for PostgreSQL or SQLite."""
    is_sqlite = database_url.strip().lower().startswith("sqlite")
    if is_sqlite:
        return {
            "connect_args": {"check_same_thread": False},
            "pool_pre_ping": True,
        }

    kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "pool_size": max(1, int(settings.DB_POOL_SIZE)),
        "max_overflow": max(0, int(settings.DB_MAX_OVERFLOW)),
        "pool_timeout": max(1, int(settings.DB_POOL_TIMEOUT)),
        "pool_recycle": max(60, int(settings.DB_POOL_RECYCLE)),
    }
    timeout_ms = int(settings.DB_STATEMENT_TIMEOUT_MS)
    if timeout_ms > 0:
        kwargs["connect_args"] = {"options": f"-c statement_timeout={timeout_ms}"}
    return kwargs


engine = create_engine(
    DATABASE_URL,
    **build_engine_kwargs(DATABASE_URL),
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


def get_db() -> Iterator[Session]:
    """Yield a SQLAlchemy database session and close it after request completion."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
