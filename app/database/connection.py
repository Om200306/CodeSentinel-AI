from sqlalchemy import text

from app.database.session import engine


def check_database_connection() -> bool:
    """Verify PostgreSQL connectivity by executing a lightweight SELECT 1 query."""
    with engine.connect() as connection:
        result = connection.execute(text("SELECT 1")).scalar_one()
    return result == 1
