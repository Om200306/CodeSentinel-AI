import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.database import check_database_connection, get_db
from app.database import connection as connection_module
from app.database import session as session_module


def test_get_db_yields_session_and_closes_on_exit(monkeypatch):
    closed = {"value": False}

    class TrackingSession(Session):
        def close(self) -> None:
            closed["value"] = True
            super().close()

    test_engine = create_engine("sqlite:///:memory:")
    test_session_local = sessionmaker(
        bind=test_engine,
        class_=TrackingSession,
        autoflush=False,
        autocommit=False,
    )
    monkeypatch.setattr(session_module, "SessionLocal", test_session_local)

    db_gen = get_db()
    db = next(db_gen)
    assert db.execute(text("SELECT 1")).scalar_one() == 1
    assert closed["value"] is False

    with pytest.raises(StopIteration):
        next(db_gen)

    assert closed["value"] is True


def test_get_db_closes_session_on_exception(monkeypatch):
    closed = {"value": False}

    class TrackingSession(Session):
        def close(self) -> None:
            closed["value"] = True
            super().close()

    test_engine = create_engine("sqlite:///:memory:")
    test_session_local = sessionmaker(
        bind=test_engine,
        class_=TrackingSession,
        autoflush=False,
        autocommit=False,
    )
    monkeypatch.setattr(session_module, "SessionLocal", test_session_local)

    db_gen = get_db()
    next(db_gen)

    with pytest.raises(RuntimeError, match="boom"):
        db_gen.throw(RuntimeError("boom"))

    assert closed["value"] is True


def test_check_database_connection_with_sqlite_engine(monkeypatch):
    test_engine = create_engine("sqlite:///:memory:")
    monkeypatch.setattr(connection_module, "engine", test_engine)
    assert check_database_connection() is True


def test_postgres_connection():
    assert check_database_connection() is True
