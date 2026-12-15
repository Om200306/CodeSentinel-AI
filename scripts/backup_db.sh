#!/usr/bin/env bash
set -euo pipefail

# CodeSentinel AI PostgreSQL backup script with checksum and retention pruning.
# Supports either direct host pg_dump or Docker Compose service execution.

BACKUP_DIR="${BACKUP_DIR:-./backups/postgres}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
POSTGRES_DB="${POSTGRES_DB:-codesentinel}"
POSTGRES_USER="${POSTGRES_USER:-codesentinel_user}"
COMPOSE_SERVICE="${POSTGRES_COMPOSE_SERVICE:-}"

mkdir -p "$BACKUP_DIR"

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_FILE="${BACKUP_DIR}/${POSTGRES_DB}_${TIMESTAMP}.dump"
CHECKSUM_FILE="${BACKUP_FILE}.sha256"

echo "[backup] Starting PostgreSQL backup to ${BACKUP_FILE}..."

if [[ -n "$COMPOSE_SERVICE" ]]; then
  docker compose exec -T "$COMPOSE_SERVICE" \
    pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --format=custom --compress=9 --no-owner --no-privileges \
    > "$BACKUP_FILE"
else
  : "${DATABASE_URL:?DATABASE_URL or POSTGRES_COMPOSE_SERVICE must be set}"
  # Strip SQLAlchemy +psycopg dialect prefix for pg_dump libpq URI compatibility.
  PG_URI="${DATABASE_URL/postgresql+psycopg:\/\//postgresql://}"
  pg_dump "$PG_URI" --format=custom --compress=9 --no-owner --no-privileges --file="$BACKUP_FILE"
fi

if [[ ! -s "$BACKUP_FILE" ]]; then
  echo "[backup] ERROR: Backup file is empty: ${BACKUP_FILE}" >&2
  rm -f "$BACKUP_FILE"
  exit 1
fi

sha256sum "$BACKUP_FILE" > "$CHECKSUM_FILE"
echo "[backup] Backup complete. Checksum written to ${CHECKSUM_FILE}"

# Prune backups older than RETENTION_DAYS
if [[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] && [[ "$RETENTION_DAYS" -gt 0 ]]; then
  find "$BACKUP_DIR" -maxdepth 1 -type f \( -name "*.dump" -o -name "*.dump.sha256" \) -mtime "+${RETENTION_DAYS}" -delete
  echo "[backup] Pruned backups older than ${RETENTION_DAYS} day(s)."
fi
