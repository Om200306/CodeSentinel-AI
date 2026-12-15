#!/usr/bin/env bash
set -euo pipefail

# CodeSentinel AI database reset & Alembic migration upgrade script.
# Resets database data (full schema reset by default, or --data-only truncate)
# and upgrades all Alembic migrations to head.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-./venv/bin/python}"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="python3"
fi

POSTGRES_DB="${POSTGRES_DB:-codesentinel}"
POSTGRES_USER="${POSTGRES_USER:-codesentinel_user}"
COMPOSE_SERVICE="${POSTGRES_COMPOSE_SERVICE:-}"
APP_ENV_VALUE="${APP_ENV:-}"

AUTO_CONFIRM="false"
DATA_ONLY="false"

usage() {
  cat <<'USAGE'
Usage: ./scripts/reset_db.sh [OPTIONS]

Reset CodeSentinel database data and upgrade all Alembic migrations to head.

Options:
  --data-only   Truncate application tables (keep schema) and run alembic upgrade head
  -y, --yes     Skip interactive confirmation prompt
  -h, --help    Show this help message

Environment variables:
  POSTGRES_COMPOSE_SERVICE  Optional Docker Compose postgres service (e.g. "postgres")
  POSTGRES_DB               Database name for Compose psql (default: codesentinel)
  POSTGRES_USER             Database user for Compose psql (default: codesentinel_user)
  DATABASE_URL              Used when POSTGRES_COMPOSE_SERVICE is unset (reads .env via app.config)
  ALLOW_PROD_DB_RESET=true  Required if APP_ENV=production
USAGE
}

for arg in "$@"; do
  case "$arg" in
    --yes|-y)
      AUTO_CONFIRM="true"
      ;;
    --data-only)
      DATA_ONLY="true"
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      echo "[reset-db] ERROR: Unknown option: ${arg}" >&2
      usage >&2
      exit 1
      ;;
  esac
done

# Resolve APP_ENV from app.config if not explicitly exported
if [[ -z "$APP_ENV_VALUE" ]]; then
  APP_ENV_VALUE="$("$PYTHON_BIN" -c "from app.config import settings; print(settings.APP_ENV)" 2>/dev/null || echo "development")"
fi

if [[ "${APP_ENV_VALUE,,}" == "production" ]] && [[ "${ALLOW_PROD_DB_RESET:-false}" != "true" ]]; then
  echo "[reset-db] REFUSED: APP_ENV is 'production'. Set ALLOW_PROD_DB_RESET=true to override." >&2
  exit 1
fi

MODE_LABEL="FULL SCHEMA RESET (drop & recreate public schema + run all migrations)"
if [[ "$DATA_ONLY" == "true" ]]; then
  MODE_LABEL="DATA-ONLY RESET (truncate all tables + upgrade migrations to head)"
fi

if [[ "$AUTO_CONFIRM" != "true" ]]; then
  echo "[reset-db] Mode: ${MODE_LABEL}"
  read -r -p "This will permanently delete all database records. Continue? [y/N] " REPLY
  if [[ ! "$REPLY" =~ ^[Yy]$ ]]; then
    echo "[reset-db] Aborted by user."
    exit 1
  fi
fi

if [[ -n "$COMPOSE_SERVICE" ]]; then
  if [[ "$DATA_ONLY" == "true" ]]; then
    echo "[reset-db] Upgrading schema first via migrate_safe.sh..."
    "${SCRIPT_DIR}/migrate_safe.sh"
    echo "[reset-db] Truncating all application tables in Compose service '${COMPOSE_SERVICE}'..."
    docker compose exec -T "$COMPOSE_SERVICE" \
      psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
DO $$
DECLARE
    tbl_list text;
BEGIN
    SELECT string_agg(format('%I.%I', schemaname, tablename), ', ')
    INTO tbl_list
    FROM pg_tables
    WHERE schemaname = 'public'
      AND tablename <> 'alembic_version';

    IF tbl_list IS NOT NULL THEN
        EXECUTE 'TRUNCATE TABLE ' || tbl_list || ' RESTART IDENTITY CASCADE';
    END IF;
END $$;
SQL
  else
    echo "[reset-db] Dropping and recreating public schema in Compose service '${COMPOSE_SERVICE}'..."
    docker compose exec -T "$COMPOSE_SERVICE" \
      psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
DROP SCHEMA IF EXISTS public CASCADE;
CREATE SCHEMA public;
SQL
    echo "[reset-db] Running all Alembic migrations to head..."
    "${SCRIPT_DIR}/migrate_safe.sh"
  fi
else
  if [[ "$DATA_ONLY" == "true" ]]; then
    echo "[reset-db] Upgrading schema first via migrate_safe.sh..."
    "${SCRIPT_DIR}/migrate_safe.sh"
    echo "[reset-db] Truncating all application tables via SQLAlchemy..."
    "$PYTHON_BIN" - <<'PY'
from sqlalchemy import text
from app.database.session import engine

url = str(engine.url)
if url.startswith("sqlite"):
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys = OFF"))
        tables = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('alembic_version', 'sqlite_sequence')")
        ).scalars().all()
        for tbl in tables:
            conn.execute(text(f'DELETE FROM "{tbl}"'))
        conn.execute(text("PRAGMA foreign_keys = ON"))
else:
    with engine.begin() as conn:
        tables = conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'")
        ).scalars().all()
        if tables:
            quoted = ", ".join(f'public."{t}"' for t in tables)
            conn.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
PY
  else
    echo "[reset-db] Resetting database schema via SQLAlchemy..."
    "$PYTHON_BIN" - <<'PY'
from pathlib import Path
from sqlalchemy import text
from app.database.session import engine

url = str(engine.url)
if url.startswith("sqlite"):
    db_path = engine.url.database
    engine.dispose()
    if db_path and db_path != ":memory:":
        p = Path(db_path)
        if p.exists():
            p.unlink()
else:
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
PY
    echo "[reset-db] Running all Alembic migrations to head..."
    "${SCRIPT_DIR}/migrate_safe.sh"
  fi
fi

echo "[reset-db] Database reset and Alembic migration upgrade completed."
