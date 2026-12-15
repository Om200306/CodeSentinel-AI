#!/usr/bin/env bash
set -euo pipefail

# Safe Alembic migration helper: verifies single head, checks current state, and runs upgrade.

PYTHON_BIN="${PYTHON_BIN:-./venv/bin/python}"
ALEMBIC_BIN="${ALEMBIC_BIN:-./venv/bin/alembic}"

if [[ ! -x "$ALEMBIC_BIN" ]]; then
  ALEMBIC_BIN="alembic"
fi

echo "[migrate] Verifying Alembic migration chain..."
"$ALEMBIC_BIN" heads

HEAD_COUNT="$("$ALEMBIC_BIN" heads | wc -l | tr -d ' ')"
if [[ "$HEAD_COUNT" != "1" ]]; then
  echo "[migrate] ERROR: Expected exactly 1 Alembic head, found ${HEAD_COUNT}. Resolve branch before migrating." >&2
  exit 1
fi

if [[ "${DRY_RUN:-false}" == "true" ]]; then
  echo "[migrate] DRY_RUN=true: printing SQL preview (current -> head)..."
  "$ALEMBIC_BIN" upgrade head --sql
  exit 0
fi

echo "[migrate] Current database revision:"
"$ALEMBIC_BIN" current || true

echo "[migrate] Applying migrations to head..."
"$ALEMBIC_BIN" upgrade head
echo "[migrate] Migration complete. New revision:"
"$ALEMBIC_BIN" current
