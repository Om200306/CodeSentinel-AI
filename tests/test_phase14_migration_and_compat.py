from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models import AuthSession, User
from app.services.auth_service import auth_service
from scripts.audit_multitenant_readiness import run_readiness_audit
from scripts.verify_multitenant_migration import verify_migrated_database


def _make_alembic_cfg(db_url: str, *, stdout: StringIO | None = None) -> Config:
    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"), stdout=stdout)
    cfg.set_main_option("script_location", str(root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    return cfg


def _create_pre_8b4d_schema(engine) -> None:
    """Create the exact schema at revision 7a3c5e9b1d40 prior to 8b4d6f1a2c50."""
    ddl_statements = [
        """
        CREATE TABLE alembic_version (
            version_num VARCHAR(32) NOT NULL PRIMARY KEY
        )
        """,
        "INSERT INTO alembic_version (version_num) VALUES ('7a3c5e9b1d40')",
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            github_user_id BIGINT NOT NULL UNIQUE,
            username VARCHAR(255) NOT NULL UNIQUE,
            email VARCHAR(255),
            avatar_url VARCHAR(500),
            role VARCHAR(32) NOT NULL DEFAULT 'developer',
            is_active BOOLEAN NOT NULL DEFAULT 1,
            encrypted_github_token TEXT,
            last_login_at DATETIME,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE repositories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            github_repo_id BIGINT NOT NULL UNIQUE,
            name VARCHAR(255) NOT NULL,
            full_name VARCHAR(255) NOT NULL UNIQUE,
            html_url VARCHAR(500) NOT NULL,
            memory_enabled BOOLEAN NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE pull_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repository_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
            number INTEGER NOT NULL,
            title VARCHAR(500) NOT NULL,
            state VARCHAR(50) NOT NULL,
            base_branch VARCHAR(255) NOT NULL,
            head_branch VARCHAR(255) NOT NULL,
            head_sha VARCHAR(64) NOT NULL,
            html_url VARCHAR(500) NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pull_request_id INTEGER REFERENCES pull_requests(id) ON DELETE CASCADE,
            repository_id INTEGER REFERENCES repositories(id) ON DELETE CASCADE,
            review_type VARCHAR(50) NOT NULL DEFAULT 'pull_request',
            branch VARCHAR(255),
            head_sha VARCHAR(64) NOT NULL,
            status VARCHAR(50) NOT NULL DEFAULT 'completed',
            overall_risk VARCHAR(50) NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            total_findings INTEGER NOT NULL DEFAULT 0,
            review_metadata JSON NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE findings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
            source VARCHAR(20) NOT NULL DEFAULT 'static',
            tool VARCHAR(50),
            rule_id VARCHAR(255),
            file_path VARCHAR(1000) NOT NULL,
            category VARCHAR(100) NOT NULL,
            severity VARCHAR(50) NOT NULL,
            title VARCHAR(500) NOT NULL,
            description TEXT NOT NULL,
            line INTEGER,
            confidence FLOAT,
            recommendation TEXT
        )
        """,
        """
        CREATE TABLE review_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
            github_comment_id BIGINT NOT NULL UNIQUE,
            file_path VARCHAR(500) NOT NULL,
            line_number INTEGER NOT NULL,
            body TEXT NOT NULL,
            created_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE test_executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
            status VARCHAR(50) NOT NULL,
            passed INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            logs TEXT NOT NULL DEFAULT '',
            executed_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE code_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repository_id INTEGER REFERENCES repositories(id) ON DELETE CASCADE,
            repository_name VARCHAR(255) NOT NULL,
            branch VARCHAR(255) NOT NULL,
            commit_sha VARCHAR(64) NOT NULL,
            file_path VARCHAR(500) NOT NULL,
            language VARCHAR(64) NOT NULL,
            symbol_name VARCHAR(255),
            chunk_type VARCHAR(64) NOT NULL DEFAULT 'block',
            start_line INTEGER NOT NULL,
            end_line INTEGER NOT NULL,
            content_hash VARCHAR(64) NOT NULL,
            content TEXT NOT NULL,
            embedding JSON NOT NULL,
            embedding_model VARCHAR(128) NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE review_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repository_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
            last_review_id INTEGER REFERENCES reviews(id) ON DELETE SET NULL,
            fingerprint VARCHAR(64) NOT NULL,
            file_path VARCHAR(500) NOT NULL,
            category VARCHAR(100) NOT NULL,
            severity VARCHAR(50) NOT NULL,
            title VARCHAR(500) NOT NULL,
            description TEXT NOT NULL,
            recommendation TEXT,
            evidence_snippet TEXT,
            line INTEGER,
            commit_sha VARCHAR(64),
            status VARCHAR(32) NOT NULL DEFAULT 'open',
            occurrence_count INTEGER NOT NULL DEFAULT 1,
            is_recurring BOOLEAN NOT NULL DEFAULT 0,
            resolution_note TEXT,
            first_seen_at DATETIME NOT NULL,
            last_seen_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE background_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id VARCHAR(128) NOT NULL UNIQUE,
            task_type VARCHAR(64) NOT NULL,
            user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            repository_id INTEGER REFERENCES repositories(id) ON DELETE SET NULL,
            pull_request_id INTEGER REFERENCES pull_requests(id) ON DELETE SET NULL,
            review_id INTEGER REFERENCES reviews(id) ON DELETE SET NULL,
            status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
            current_stage VARCHAR(128),
            progress INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            payload JSON NOT NULL DEFAULT '{}',
            result JSON,
            dedup_key VARCHAR(255),
            created_at DATETIME NOT NULL,
            started_at DATETIME,
            completed_at DATETIME,
            updated_at DATETIME NOT NULL
        )
        """,
        """
        CREATE TABLE auth_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_jti VARCHAR(64) NOT NULL UNIQUE,
            refresh_token_hash VARCHAR(128) NOT NULL UNIQUE,
            user_agent VARCHAR(500),
            ip_address VARCHAR(64),
            expires_at DATETIME NOT NULL,
            revoked_at DATETIME,
            created_at DATETIME NOT NULL
        )
        """,
    ]
    with engine.begin() as conn:
        for stmt in ddl_statements:
            conn.execute(text(stmt))


def test_real_alembic_upgrade_backfill_and_rollback_sql(tmp_path, monkeypatch):
    db_file = tmp_path / "phase14_compat.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setattr(settings, "DATABASE_URL", db_url)
    monkeypatch.setattr(settings, "ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK", False)

    engine = create_engine(db_url)
    try:
        _create_pre_8b4d_schema(engine)
        now = datetime.now(UTC)
        encrypted_legacy_pat = auth_service.encrypt_github_token("ghp_legacyusertoken123456")

        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, github_user_id, username, email, role, is_active, encrypted_github_token, created_at, updated_at) "
                    "VALUES "
                    "(1, 1001, 'legacy_admin', 'admin@example.com', 'admin', 1, :tok, :now, :now), "
                    "(2, 1002, 'legacy_dev', 'dev@example.com', 'developer', 1, :tok, :now, :now), "
                    "(3, 1003, 'legacy_viewer', 'viewer@example.com', 'viewer', 1, NULL, :now, :now)"
                ),
                {"tok": encrypted_legacy_pat, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO repositories (id, user_id, github_repo_id, name, full_name, html_url, memory_enabled, created_at) "
                    "VALUES "
                    "(10, 2, 90010, 'legacy-svc', 'legacy_dev/legacy-svc', 'https://github.com/legacy_dev/legacy-svc', 1, :now), "
                    "(11, NULL, 90011, 'orphan-repo', 'unknown/orphan-repo', 'https://github.com/unknown/orphan-repo', 1, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO pull_requests (id, repository_id, number, title, state, base_branch, head_branch, head_sha, html_url, created_at, updated_at) "
                    "VALUES (20, 10, 42, 'Legacy PR', 'open', 'main', 'feat', 'deadbeef', 'https://github.com/legacy_dev/legacy-svc/pull/42', :now, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO reviews (id, pull_request_id, repository_id, review_type, branch, head_sha, status, overall_risk, summary, total_findings, created_at) "
                    "VALUES (30, 20, NULL, 'pull_request', 'feat', 'deadbeef', 'completed', 'medium', 'ok', 1, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO findings (id, review_id, source, tool, rule_id, file_path, category, severity, title, description, line, confidence, recommendation) "
                    "VALUES (40, 30, 'agent', 'security', 'SQLI', 'app.py', 'security', 'high', 'SQLi', 'Unsafe query', 10, 0.95, 'Use params')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO code_chunks (id, repository_id, repository_name, branch, commit_sha, file_path, language, start_line, end_line, content_hash, content, embedding, embedding_model, created_at, updated_at) "
                    "VALUES (50, 10, 'legacy_dev/legacy-svc', 'main', 'deadbeef', 'app.py', 'Python', 1, 5, 'hash50', 'def f(): pass', '[0.1, 0.2]', 'local-hash-128', :now, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO review_memories (id, repository_id, last_review_id, fingerprint, file_path, category, severity, title, description, status, occurrence_count, is_recurring, first_seen_at, last_seen_at, updated_at) "
                    "VALUES (60, 10, 30, 'fp-legacy', 'app.py', 'security', 'high', 'SQLi', 'Unsafe query', 'open', 1, 0, :now, :now, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO background_jobs (id, task_id, task_type, user_id, repository_id, pull_request_id, review_id, status, progress, payload, created_at, updated_at) "
                    "VALUES (70, 'legacy-job-42', 'pull_request_review', 2, 10, 20, 30, 'SUCCESS', 100, '{}', :now, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO auth_sessions (id, user_id, token_jti, refresh_token_hash, expires_at, created_at) "
                    "VALUES (80, 2, 'legacy-jti-1', 'legacy-refresh-hash', :exp, :now)"
                ),
                {"exp": now + timedelta(days=7), "now": now},
            )

        # Pre-migration readiness flags the unowned orphan repository explicitly
        pre_audit = run_readiness_audit(database_url=db_url)
        assert pre_audit["summary"]["repositories"]["repositories_without_legacy_user_id"] == 1

        cfg = _make_alembic_cfg(db_url)
        command.upgrade(cfg, "head")

        # Post-migration invariant verification passes with zero privilege escalation
        report = verify_migrated_database(database_url=db_url)
        assert report["verification_status"] == "passed", report
        assert report["alembic"]["at_single_head"] is True
        assert report["legacy_pat_fallback_disabled"] is True
        assert report["record_counts"]["reviews"] == 1
        assert report["record_counts"]["code_chunks"] == 1
        assert report["record_counts"]["review_memories"] == 1
        assert report["record_counts"]["auth_sessions"] == 1
        assert len(report["warnings"]) >= 1

        tables_after_up = set(inspect(engine).get_table_names())
        assert {"organizations", "organization_members", "repository_members", "invitations", "audit_logs"}.issubset(tables_after_up)

        session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        with session_local() as db:
            dev = db.get(User, 2)
            assert dev is not None and dev.platform_role == "user"
            assert auth_service.decrypt_github_token(dev.encrypted_github_token) == "ghp_legacyusertoken123456"
            viewer = db.get(User, 3)
            assert viewer is not None and viewer.platform_role == "user"
            sess = db.get(AuthSession, 80)
            assert sess is not None and sess.token_jti == "legacy-jti-1"

        # Verify Postgres rollback SQL cleanly reverts 8b4d6f1a2c50 -> 7a3c5e9b1d40
        pg_url = "postgresql+psycopg://user:pass@localhost:5432/codesentinel"
        monkeypatch.setattr(settings, "DATABASE_URL", pg_url)
        sql_buf = StringIO()
        pg_cfg = _make_alembic_cfg(pg_url, stdout=sql_buf)
        with redirect_stdout(sql_buf):
            command.downgrade(pg_cfg, "8b4d6f1a2c50:7a3c5e9b1d40", sql=True)
        downgrade_sql = sql_buf.getvalue()
        assert "DROP TABLE audit_logs" in downgrade_sql
        assert "DROP TABLE repository_members" in downgrade_sql
        assert "DROP TABLE organizations" in downgrade_sql
        assert "DROP COLUMN platform_role" in downgrade_sql
    finally:
        engine.dispose()


def test_phase14_verifier_detects_cross_org_or_missing_owner_violations(tmp_path):
    from app.database.base import Base
    from app.models import (
        Organization,
        OrganizationMember,
        Repository,
    )
    from scripts.verify_multitenant_migration import main

    db_file = tmp_path / "phase14_broken.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_engine(db_url)
    try:
        Base.metadata.create_all(engine)
        session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        with session_local() as db:
            sa = User(github_user_id=1, username="sa", role="admin", platform_role="super_admin")
            alice = User(github_user_id=2, username="alice", role="developer", platform_role="user")
            db.add_all([sa, alice])
            db.flush()
            org = Organization(name="Org", slug="org", created_by_user_id=sa.id)
            db.add(org)
            db.flush()
            db.add(OrganizationMember(organization_id=org.id, user_id=alice.id, role="member"))
            repo = Repository(
                organization_id=org.id,
                owner_user_id=alice.id,
                github_repo_id=991,
                name="demo",
                full_name="org/demo",
                html_url="https://github.com/org/demo",
                status="active",
            )
            db.add(repo)
            db.flush()
            # Missing RepositoryMember owner row violates post-migration invariant
            db.commit()

        report = verify_migrated_database(database_url=db_url, require_alembic_head=False)
        assert report["verification_status"] == "failed"
        assert any("exactly 1 owner" in item for item in report["failures"])
        assert main(["--database-url", db_url, "--skip-alembic-head-check"]) == 1
    finally:
        engine.dispose()
