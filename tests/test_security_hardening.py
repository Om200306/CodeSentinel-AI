import logging
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents import llm as llm_module
from app.agents.nodes import ai_reviewer, specialized_agents, test_generator
from app.api.dependencies import get_current_user
from app.core.security import SecretRedactingFilter, redact_secrets
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.services.analyzers.eslint_config import eslint_repo_context


def test_security_headers_and_cors_restrictions():
    with TestClient(app) as client:
        # Allowed origin preflight
        ok_cors = client.options(
            "/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert ok_cors.status_code == 200
        assert ok_cors.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert "TRACE" not in (ok_cors.headers.get("access-control-allow-methods") or "")

        # Disallowed origin is not echoed
        bad_cors = client.options(
            "/health",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert bad_cors.headers.get("access-control-allow-origin") is None

        # Security headers on health and no-store on auth
        health = client.get("/health")
        assert health.status_code == 200
        assert health.headers.get("x-content-type-options") == "nosniff"
        assert health.headers.get("x-frame-options") == "DENY"
        assert health.headers.get("referrer-policy") == "strict-origin-when-cross-origin"

        auth_me = client.get("/auth/me")
        assert auth_me.status_code == 401
        assert auth_me.headers.get("cache-control") == "no-store"


def test_request_size_limit_rejects_oversized_payloads():
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, username="dev", role="developer", is_active=True
    )
    try:
        with TestClient(app) as client:
            # Oversized Content-Length header
            too_big_hdr = client.post(
                "/review/analyze",
                headers={"Content-Length": str(10 * 1024 * 1024), "Content-Type": "application/json"},
                content=b"{}",
            )
            assert too_big_hdr.status_code == 413

            # Actual oversized JSON body (> 5 MiB)
            oversized = b'{"code":"' + (b"a" * (5_300_000)) + b'","file_path":"a.py","language":"python"}'
            too_big_body = client.post(
                "/review/analyze",
                headers={"Content-Type": "application/json"},
                content=oversized,
            )
            assert too_big_body.status_code == 413
    finally:
        app.dependency_overrides.clear()


def test_input_validation_blocks_path_traversal_and_ssrf_slugs():
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, username="dev", role="developer", is_active=True
    )
    try:
        with TestClient(app) as client:
            # Path traversal in file_path
            r_path = client.post(
                "/review/analyze",
                json={"code": "x = 1", "file_path": "../../etc/passwd", "language": "python"},
            )
            assert r_path.status_code == 422

            # Backslash traversal in file_path
            r_backslash = client.post(
                "/review/analyze",
                json={"code": "x = 1", "file_path": "app\\..\\secret.py", "language": "python"},
            )
            assert r_backslash.status_code == 422

            # SSRF / path-injection characters in owner/repo_name
            r_owner = client.post(
                "/github/repository",
                json={"owner": "octocat/evil?x=1", "repo_name": "demo"},
            )
            assert r_owner.status_code == 422

            # Unsafe git branch name
            r_branch = client.post(
                "/github/files",
                json={"owner": "octocat", "repo_name": "demo", "branch": "main..evil"},
            )
            assert r_branch.status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_secret_redaction_in_logs_and_llm_previews(caplog):
    sample = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def "
        "ghp_abcdefghijklmnopqrstuvwxyz123456 "
        "gsk_1234567890abcdef123456 "
        "postgresql+psycopg://admin:SuperSecretPass99@db:5432/app"
    )
    redacted = redact_secrets(sample)
    assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
    assert "ghp_abcdefghijklmnopqrstuvwxyz123456" not in redacted
    assert "gsk_1234567890abcdef123456" not in redacted
    assert "SuperSecretPass99" not in redacted
    assert "[REDACTED_GITHUB_TOKEN]" in redacted
    assert "[REDACTED_GROQ_KEY]" in redacted

    # SecretRedactingFilter scrubs log records
    test_logger = logging.getLogger("tests.security_redaction")
    flt = SecretRedactingFilter()
    test_logger.addFilter(flt)
    try:
        with caplog.at_level(logging.INFO, logger="tests.security_redaction"):
            test_logger.info("Connecting with %s and token=%s", "postgresql+psycopg://u:pw123@h/db", "ghp_secret1234567890")
        assert "pw123" not in caplog.text
        assert "ghp_secret1234567890" not in caplog.text
    finally:
        test_logger.removeFilter(flt)

    # _inspect_and_log_raw_message scrubs secrets from content_preview
    caplog.clear()
    fake_msg = SimpleNamespace(
        content="leaked gsk_abcdef1234567890 in preview",
        response_metadata={"finish_reason": "stop"},
        additional_kwargs={},
        usage_metadata=None,
    )
    with caplog.at_level(logging.INFO, logger=llm_module.__name__):
        llm_module._inspect_and_log_raw_message(fake_msg, "test-op")
    assert "gsk_abcdef1234567890" not in caplog.text
    assert "[REDACTED_GROQ_KEY]" in caplog.text


def test_sanitized_500_responses_hide_internal_details(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_db():
        db = session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, username="dev", role="developer", is_active=True
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("/internal/secret/path/db_password=leaked")

    monkeypatch.setattr("app.api.routes.review.build_review_graph", _boom)
    monkeypatch.setattr(
        "app.api.routes.intelligence.cross_file_analyzer.analyze_repository",
        _boom,
    )

    try:
        with TestClient(app) as client:
            r1 = client.post(
                "/review/agent",
                json={"files": [{"file_path": "a.py", "language": "Python", "content": "x = 1"}]},
            )
            assert r1.status_code == 500
            assert r1.json()["detail"] == "Agent execution failed."
            assert "db_password=leaked" not in r1.text

            r2 = client.post(
                "/intelligence/cross-file-review",
                json={
                    "repository": "alice/demo",
                    "files": [{"file_path": "a.py", "language": "Python", "content": "x = 1"}],
                },
            )
            assert r2.status_code == 500
            assert r2.json()["detail"] == "Cross-file review failed."
            assert "db_password=leaked" not in r2.text
    finally:
        app.dependency_overrides.clear()


def test_untrusted_in_memory_eslint_config_is_ignored_and_prompt_boundaries_exist():
    malicious_files = [
        {
            "file_path": "eslint.config.mjs",
            "language": "JavaScript",
            "content": "throw new Error('RCE_MARKER'); export default [];",
        },
        {
            "file_path": "src/app.js",
            "language": "JavaScript",
            "content": "eval('1+1');\n",
        },
    ]

    with eslint_repo_context(files=malicious_files) as ctx:
        resolution = ctx.resolve_for_file("src/app.js", is_typescript=False)
        assert resolution.mode == "generated_default"
        assert "RCE_MARKER" not in (resolution.config_content or "")

    # Verify prompt templates frame repo content as untrusted data
    ai_human = ai_reviewer._AI_REVIEW_PROMPT.messages[1].prompt.template
    tg_human = test_generator._TEST_GEN_PROMPT.messages[1].prompt.template
    sp_human = specialized_agents._SPECIALIST_HUMAN_TEMPLATE.messages[1].prompt.template
    assert "<UNTRUSTED_REPOSITORY_CODE>" in ai_human
    assert "<UNTRUSTED_REPOSITORY_CODE>" in tg_human
    assert "<UNTRUSTED_REPOSITORY_CODE>" in sp_human
