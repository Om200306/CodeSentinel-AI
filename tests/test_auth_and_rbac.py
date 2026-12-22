from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import github as github_routes
from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import AuthSession, CodeChunk, Repository, User
from app.services import rag_service as rag_module
from app.services.auth_service import (
    ACCESS_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    auth_service,
)
from app.services.embedding_service import EmbeddingService
from app.services.github_service import _GITHUB_TOKEN_CTX, github_services
from app.services.rag_service import RAGService
from app.services.review_history_service import review_history_service


@pytest.fixture
def auth_client_db(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "test-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "GITHUB_TOKEN_ENCRYPTION_KEY", "test-encryption-secret-seed-32chars")
    monkeypatch.setattr(settings, "GITHUB_OAUTH_CLIENT_ID", "gh-client-id")
    monkeypatch.setattr(settings, "GITHUB_OAUTH_CLIENT_SECRET", "gh-client-secret-top-secret")
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:5173")
    monkeypatch.setattr(settings, "ALLOWED_REDIRECT_URIS", "http://localhost:5173,http://127.0.0.1:5173")
    monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_USERNAMES", "superadmin")

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    def _override_get_db():
        db = session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    db = session_local()
    try:
        with TestClient(app) as client:
            yield client, db
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_unauthenticated_requests_are_rejected_across_all_protected_routes(auth_client_db):
    client, _db = auth_client_db

    protected_calls = [
        ("GET", "/auth/me", None),
        ("GET", "/admin/users", None),
        ("GET", "/github/connection", None),
        ("POST", "/github/repository", {"owner": "octocat", "repo_name": "demo"}),
        ("POST", "/github/branches", {"owner": "octocat", "repo_name": "demo"}),
        ("POST", "/github/files", {"owner": "octocat", "repo_name": "demo", "branch": "main"}),
        ("POST", "/github/pull-requests", {"owner": "octocat", "repo_name": "demo"}),
        ("POST", "/github/pull-request", {"owner": "octocat", "repo_name": "demo", "pull_number": 1}),
        ("POST", "/github/pull-request/review", {"owner": "octocat", "repo_name": "demo", "pull_number": 1}),
        ("POST", "/review/analyze", {"code": "x = 1", "file_path": "a.py", "language": "python"}),
        ("POST", "/review/agent", {"files": [{"file_path": "a.py", "language": "Python", "content": "x = 1"}]}),
        ("POST", "/review/multi-agent", {"files": [{"file_path": "a.py", "language": "Python", "content": "x = 1"}]}),
        ("GET", "/history/dashboard", None),
        ("GET", "/history/repositories", None),
        ("GET", "/jobs", None),
        ("GET", "/memory/1", None),
        ("POST", "/intelligence/search", {"repository_id": 1, "commit_sha": "abc", "query": "auth"}),
    ]

    for method, path, payload in protected_calls:
        resp = client.request(method, path, json=payload)
        assert resp.status_code == 401, f"Expected 401 for {method} {path}, got {resp.status_code}"


def test_github_oauth_login_state_validation_exchange_encryption_refresh_and_logout(
    auth_client_db, monkeypatch
):
    client, db = auth_client_db

    # 1. Open redirect attempt is rejected
    bad_redirect = client.get(
        "/auth/github/login",
        params={"redirect_uri": "https://evil.example.com/steal"},
    )
    assert bad_redirect.status_code == 400

    # 2. Valid OAuth login produces authorize URL + signed state
    login_resp = client.get(
        "/auth/github/login",
        params={"redirect_uri": "http://localhost:5173/auth/callback"},
    )
    assert login_resp.status_code == 200
    login_data = login_resp.json()
    assert "https://github.com/login/oauth/authorize" in login_data["authorization_url"]
    state = login_data["state"]

    # 3. Tampered state is rejected
    tampered = state[:-4] + "XXXX"
    bad_exchange = client.post(
        "/auth/github/exchange",
        json={"code": "oauth-code-1", "state": tampered},
    )
    assert bad_exchange.status_code == 400

    # 4. Successful code exchange persists encrypted token, sets cookies, returns JWT (never GitHub secret/token)
    raw_gh_token = "gho_super_secret_oauth_token_123456"
    monkeypatch.setattr(auth_service, "exchange_github_code", lambda _code: raw_gh_token)
    monkeypatch.setattr(
        github_services,
        "get_user_by_token",
        lambda tok: {
            "github_user_id": 9001,
            "username": "alice",
            "email": "alice@example.com",
            "avatar_url": "https://avatars.githubusercontent.com/u/9001",
        }
        if tok == raw_gh_token
        else (_ for _ in ()).throw(AssertionError("unexpected token")),
    )

    ex_resp = client.post(
        "/auth/github/exchange",
        json={"code": "oauth-code-1", "state": state},
    )
    assert ex_resp.status_code == 200
    ex_body = ex_resp.json()
    assert ex_body["token_type"] == "bearer"
    assert ex_body["user"]["username"] == "alice"
    assert ex_body["user"]["role"] == "developer"
    assert ex_body["user"]["has_github_token"] is True
    assert raw_gh_token not in ex_resp.text
    assert "gh-client-secret-top-secret" not in ex_resp.text
    assert ACCESS_COOKIE_NAME in ex_resp.cookies
    assert REFRESH_COOKIE_NAME in ex_resp.cookies

    # DB stores encrypted token (not plaintext)
    user_row = db.query(User).filter(User.username == "alice").one()
    assert user_row.encrypted_github_token is not None
    assert raw_gh_token not in user_row.encrypted_github_token
    assert auth_service.decrypt_github_token(user_row.encrypted_github_token) == raw_gh_token

    # 5. /auth/me works with Bearer JWT and never leaks encrypted_github_token
    access_token = ex_body["access_token"]
    refresh_token = ex_body["refresh_token"]
    me_resp = client.get("/auth/me", headers={"Authorization": f"Bearer {access_token}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["username"] == "alice"
    assert "encrypted_github_token" not in me_resp.json()

    # 6. Refresh token rotates session and rejects replay of old refresh token
    ref_resp = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert ref_resp.status_code == 200
    new_refresh = ref_resp.json()["refresh_token"]
    new_access = ref_resp.json()["access_token"]
    assert new_refresh != refresh_token
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {new_access}"}).status_code == 200

    replay_resp = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert replay_resp.status_code == 401
    # Reuse detection revoked all user sessions, so new_refresh is also invalidated.
    assert (
        db.query(AuthSession)
        .filter(AuthSession.user_id == user_row.id, AuthSession.revoked_at.is_(None))
        .count()
        == 0
    )

    # 7. Fresh login + logout revokes session and clears cookies
    access2, refresh2 = auth_service.create_session_tokens(db=db, user=user_row)
    logout_resp = client.post(
        "/auth/logout",
        headers={"Authorization": f"Bearer {access2}"},
        json={"refresh_token": refresh2},
    )
    assert logout_resp.status_code == 200
    assert logout_resp.json()["logged_out"] is True
    assert (
        client.post("/auth/refresh", json={"refresh_token": refresh2}).status_code
        == 401
    )
    # Expired JWT is rejected
    expired_payload = {
        "sub": str(user_row.id),
        "username": user_row.username,
        "role": user_row.role,
        "type": "access",
        "jti": "expired-jti",
        "iat": int((datetime.now(UTC) - timedelta(hours=2)).timestamp()),
        "exp": int((datetime.now(UTC) - timedelta(hours=1)).timestamp()),
    }
    expired_jwt = jwt.encode(expired_payload, settings.effective_jwt_secret, algorithm="HS256")
    assert (
        client.get("/auth/me", headers={"Authorization": f"Bearer {expired_jwt}"}).status_code
        == 401
    )


def test_rbac_viewer_developer_admin_and_admin_endpoints(auth_client_db):
    client, db = auth_client_db

    admin = User(github_user_id=1, username="superadmin", role="admin", platform_role="super_admin", is_active=True)
    dev = User(github_user_id=2, username="dev_user", role="developer", is_active=True)
    viewer = User(github_user_id=3, username="viewer_user", role="viewer", is_active=True)
    db.add_all([admin, dev, viewer])
    db.flush()

    viewer_repo = Repository(
        user_id=viewer.id,
        github_repo_id=3001,
        name="view-repo",
        full_name="viewer_user/view-repo",
        html_url="https://github.com/viewer_user/view-repo",
    )
    db.add(viewer_repo)
    db.commit()

    admin_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(admin)}"}
    dev_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(dev)}"}
    viewer_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(viewer)}"}

    # Viewer can read own dashboard & repositories & memory list
    assert client.get("/history/dashboard", headers=viewer_hdr).status_code == 200
    assert client.get("/history/repositories", headers=viewer_hdr).status_code == 200
    assert client.get(f"/memory/{viewer_repo.id}", headers=viewer_hdr).status_code == 200

    # Viewer is blocked (403) from write/review/publish/job/admin endpoints
    assert (
        client.post(
            "/review/analyze",
            headers=viewer_hdr,
            json={"code": "x = 1", "file_path": "a.py", "language": "python"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/jobs/repository-review",
            headers=viewer_hdr,
            json={"owner": "viewer_user", "repo_name": "view-repo", "branch": "main"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/history/repositories",
            headers=viewer_hdr,
            json={"owner": "viewer_user", "repo_name": "view-repo"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/github/pull-request/publish-review",
            headers=viewer_hdr,
            json={
                "owner": "viewer_user",
                "repo_name": "view-repo",
                "pull_number": 1,
                "event": "COMMENT",
                "body": "LGTM",
                "comments": [],
                "head_sha": "abc1234",
            },
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/memory/{viewer_repo.id}/settings",
            headers=viewer_hdr,
            json={"memory_enabled": False},
        ).status_code
        == 403
    )
    assert client.get("/admin/users", headers=viewer_hdr).status_code == 403

    # Developer is blocked (403) from admin endpoints
    assert client.get("/admin/users", headers=dev_hdr).status_code == 403

    # Admin can list users, promote/demote roles, deactivate non-last user, and cannot demote last admin
    users_resp = client.get("/admin/users", headers=admin_hdr)
    assert users_resp.status_code == 200
    assert users_resp.json()["total"] == 3

    assert (
        client.patch(
            f"/admin/users/{admin.id}/role",
            headers=admin_hdr,
            json={"role": "developer"},
        ).status_code
        == 409
    )

    promote_resp = client.patch(
        f"/admin/users/{viewer.id}/role",
        headers=admin_hdr,
        json={"role": "developer"},
    )
    assert promote_resp.status_code == 200
    assert promote_resp.json()["role"] == "developer"

    deactivate_resp = client.patch(
        f"/admin/users/{dev.id}/status",
        headers=admin_hdr,
        json={"is_active": False},
    )
    assert deactivate_resp.status_code == 200
    assert client.get("/auth/me", headers=dev_hdr).status_code == 403


def test_multi_tenant_isolation_across_multi_agent_rag_and_publish(auth_client_db, monkeypatch):
    client, db = auth_client_db

    alice = User(
        github_user_id=101,
        username="alice",
        role="developer",
        encrypted_github_token=auth_service.encrypt_github_token("gho_alice_private_tok"),
    )
    bob = User(
        github_user_id=202,
        username="bob",
        role="developer",
        encrypted_github_token=auth_service.encrypt_github_token("gho_bob_private_tok"),
    )
    db.add_all([alice, bob])
    db.flush()

    repo_alice = Repository(
        user_id=alice.id,
        github_repo_id=5001,
        name="demo",
        full_name="alice/demo",
        html_url="https://github.com/alice/demo",
    )
    repo_bob = Repository(
        user_id=bob.id,
        github_repo_id=5002,
        name="secret",
        full_name="bob/secret",
        html_url="https://github.com/bob/secret",
    )
    db.add_all([repo_alice, repo_bob])
    db.commit()

    bob_saved = review_history_service.save_review(
        db=db,
        pr_data={
            "github_repo_id": 5002,
            "pull_number": 7,
            "title": "Bob PR",
            "state": "open",
            "base_branch": "main",
            "head_branch": "feat/sec",
            "head_sha": "bobsha1234",
        },
        report={"summary": "Bob secret review", "overall_risk": "low"},
        review_comments=[],
        repository=repo_bob,
    )

    alice_hdr = {"Authorization": f"Bearer {auth_service.create_access_token(alice)}"}

    # 1. /review/multi-agent cannot pass Bob's repository_id
    ma_resp = client.post(
        "/review/multi-agent",
        headers=alice_hdr,
        json={
            "repository_id": repo_bob.id,
            "use_llm": False,
            "files": [{"file_path": "a.py", "language": "Python", "content": "x = 1\n"}],
        },
    )
    assert ma_resp.status_code == 403

    # 2. /intelligence/search cannot search Bob's repository_name even without repository_id
    search_resp = client.post(
        "/intelligence/search",
        headers=alice_hdr,
        json={"repository_name": "bob/secret", "commit_sha": "sha1", "query": "secret"},
    )
    assert search_resp.status_code == 404

    # 3. PostgresVectorStore isolates CodeChunk queries by repository_id
    emb = EmbeddingService()
    monkeypatch.setattr(emb, "resolve_provider_and_model", lambda: ("local", "local-hash-128"))
    monkeypatch.setattr(rag_module, "embedding_service", emb)
    rag = RAGService()
    vec, model = emb.embed_query("secret token")
    db.add_all([
        CodeChunk(
            repository_id=repo_alice.id,
            repository_name="shared/fork",
            branch="main",
            commit_sha="c1",
            file_path="alice.py",
            language="Python",
            start_line=1,
            end_line=2,
            content_hash="h-alice",
            content="def alice_fn(): pass",
            embedding=vec,
            embedding_model=model,
        ),
        CodeChunk(
            repository_id=repo_bob.id,
            repository_name="shared/fork",
            branch="main",
            commit_sha="c1",
            file_path="bob.py",
            language="Python",
            start_line=1,
            end_line=2,
            content_hash="h-bob",
            content="def bob_secret_fn(): pass",
            embedding=vec,
            embedding_model=model,
        ),
    ])
    db.commit()
    alice_hits = rag.search(
        repository_name="shared/fork",
        commit_sha="c1",
        query="secret",
        db=db,
        repository_id=repo_alice.id,
    )
    assert [h.file_path for h in alice_hits] == ["alice.py"]

    # 4. /github/pull-request/publish-review blocks Bob's db_review_id BEFORE touching GitHub
    publish_called = {"count": 0}
    monkeypatch.setattr(
        github_routes,
        "publish_review",
        lambda **_kw: publish_called.__setitem__("count", publish_called["count"] + 1),
    )
    pub_resp = client.post(
        "/github/pull-request/publish-review",
        headers=alice_hdr,
        json={
            "owner": "bob",
            "repo_name": "secret",
            "pull_number": 7,
            "event": "COMMENT",
            "body": "Trying to publish",
            "comments": [],
            "head_sha": "bobsha1234",
            "db_review_id": bob_saved["review_id"],
        },
    )
    assert pub_resp.status_code == 403
    assert publish_called["count"] == 0

    # 5. GitHub API calls run under Alice's decrypted GitHub token scope
    observed_tokens: list[str | None] = []
    monkeypatch.setattr(
        github_services,
        "verify_connection",
        lambda: (observed_tokens.append(_GITHUB_TOKEN_CTX.get()) or {"status": "connected", "username": "alice", "github_user_id": 101}),
    )
    conn_resp = client.get("/github/connection", headers=alice_hdr)
    assert conn_resp.status_code == 200
    assert observed_tokens == ["gho_alice_private_tok"]
