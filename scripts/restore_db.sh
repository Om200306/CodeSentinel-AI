#!/usr/bin/env bash
set -euo pipefail

# CodeSentinel AI PostgreSQL restore script with SHA-256 verification and explicit confirmation.

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <backup_file.dump> [--yes]" >&2
  exit 1
fi

BACKUP_FILE="$1"
AUTO_CONFIRM="${2:-}"
POSTGRES_DB="${POSTGRES_DB:-codesentinel}"
POSTGRES_USER="${POSTGRES_USER:-codesentinel_user}"
COMPOSE_SERVICE="${POSTGRES_COMPOSE_SERVICE:-}"

if [[ ! -f "$BACKUP_FILE" ]]; then
  echo "[restore] ERROR: Backup file not found: ${BACKUP_FILE}" >&2
  exit 1
fi

CHECKSUM_FILE="${BACKUP_FILE}.sha256"
if [[ -f "$CHECKSUM_FILE" ]]; then
  echo "[restore] Verifying SHA-256 checksum..."
  sha256sum -c "$CHECKSUM_FILE"
else
  echo "[restore] WARNING: No .sha256 checksum file found alongside ${BACKUP_FILE}."
fi

if [[ "$AUTO_CONFIRM" != "--yes" ]]; then
  read -r -p "This will overwrite tables in '${POSTGRES_DB}'. Continue? [y/N] " REPLY
  if [[ ! "$REPLY" =~ ^[Yy]$ ]]; then
    echo "[restore] Aborted by user."
    exit 1
  fi
fi

echo "[restore] Restoring ${BACKUP_FILE} into ${POSTGRES_DB}..."
if [[ -n "$COMPOSE_SERVICE" ]]; then
  docker compose exec -T "$COMPOSE_SERVICE" \
    pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --clean --if-exists --no-owner --no-privileges --single-transaction \
    < "$BACKUP_FILE"
else
  : "${DATABASE_URL:?DATABASE_URL or POSTGRES_COMPOSE_SERVICE must be set}"
  PG_URI="${DATABASE_URL/postgresql+psycopg:\/\//postgresql://}"
  pg_restore --dbname="$PG_URI" --clean --if-exists --no-owner --no-privileges --single-transaction "$BACKUP_FILE"
fi

echo "[restore] Restore completed successfully."
