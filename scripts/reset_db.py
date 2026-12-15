#!/usr/bin/env python3
"""Reset CodeSentinel AI database data and upgrade all Alembic migrations to head."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import settings


def _build_alembic_config(database_url: str) -> Config:
    alembic_ini = ROOT_DIR / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(ROOT_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return cfg


def _verify_single_alembic_head(cfg: Config) -> str:
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    if len(heads) != 1:
        raise RuntimeError(
            f"Expected exactly 1 Alembic head, found {len(heads)}: {heads}"
        )
    return heads[0]


def _truncate_all_tables(engine: Engine) -> int:
    url = str(engine.url)
    count = 0
    if url.startswith("sqlite"):
        with engine.begin() as conn:
            conn.execute(text("PRAGMA foreign_keys = OFF"))
            tables = (
                conn.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT IN ('alembic_version', 'sqlite_sequence')"
                    )
                )
                .scalars()
                .all()
            )
            for table in tables:
                conn.execute(text(f'DELETE FROM "{table}"'))
                count += 1
            conn.execute(text("PRAGMA foreign_keys = ON"))
        return count

    with engine.begin() as conn:
        tables = (
            conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                )
            )
            .scalars()
            .all()
        )
        if tables:
            quoted = ", ".join(f'public."{table}"' for table in tables)
            conn.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
            count = len(tables)
    return count


def _drop_and_recreate_schema(engine: Engine) -> None:
    url = str(engine.url)
    if url.startswith("sqlite"):
        db_path = engine.url.database
        engine.dispose()
        if db_path and db_path != ":memory:":
            path = Path(db_path)
            if path.exists():
                path.unlink()
        return

    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


def reset_and_upgrade_database(
    *,
    database_url: str,
    data_only: bool = False,
    allow_production: bool = False,
) -> dict[str, object]:
    """Reset database data and run Alembic migrations up to head."""
    env_name = (os.getenv("APP_ENV") or settings.APP_ENV or "development").strip().lower()
    if env_name == "production" and not allow_production:
        raise PermissionError(
            "Refused to reset database while APP_ENV=production. "
            "Pass --allow-prod or set ALLOW_PROD_DB_RESET=true to override."
        )

    alembic_cfg = _build_alembic_config(database_url)
    head_revision = _verify_single_alembic_head(alembic_cfg)

    # Ensure migrations/env.py picks up the same target URL if overridden via CLI/env.
    os.environ["DATABASE_URL"] = database_url
    settings.DATABASE_URL = database_url

    engine = create_engine(database_url)
    try:
        if data_only:
            command.upgrade(alembic_cfg, "head")
            truncated = _truncate_all_tables(engine)
            return {
                "mode": "data_only",
                "truncated_tables": truncated,
                "alembic_head": head_revision,
            }

        _drop_and_recreate_schema(engine)
    finally:
        engine.dispose()

    command.upgrade(alembic_cfg, "head")
    return {
        "mode": "full_reset",
        "truncated_tables": None,
        "alembic_head": head_revision,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reset CodeSentinel AI database data and upgrade all Alembic migrations to head.",
    )
    parser.add_argument(
        "--data-only",
        action="store_true",
        help="Truncate all application tables (keep schema) and run alembic upgrade head.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompt.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Override DATABASE_URL from environment/.env.",
    )
    parser.add_argument(
        "--allow-prod",
        action="store_true",
        help="Explicitly allow resetting when APP_ENV=production.",
    )
    args = parser.parse_args(argv)

    target_url = (args.database_url or settings.DATABASE_URL or "").strip()
    if not target_url:
        print("[reset-db] ERROR: DATABASE_URL is not configured.", file=sys.stderr)
        return 1

    allow_prod = args.allow_prod or (os.getenv("ALLOW_PROD_DB_RESET", "").lower() == "true")

    if not args.yes:
        mode = "DATA-ONLY TRUNCATE" if args.data_only else "FULL SCHEMA RESET"
        print(f"[reset-db] Mode: {mode}")
        reply = input("This will permanently delete all database records. Continue? [y/N] ").strip()
        if reply.lower() not in {"y", "yes"}:
            print("[reset-db] Aborted by user.")
            return 1

    try:
        result = reset_and_upgrade_database(
            database_url=target_url,
            data_only=args.data_only,
            allow_production=allow_prod,
        )
    except PermissionError as exc:
        print(f"[reset-db] REFUSED: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[reset-db] ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"[reset-db] Completed ({result['mode']}). "
        f"Alembic upgraded to head: {result['alembic_head']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
