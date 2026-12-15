import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agents import graph as graph_module
from app.agents import llm as llm_module
from app.api.routes import jobs as jobs_route
from app.api.routes import review as review_route
from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import Repository, ReviewMemory, User
from app.services import embedding_service as emb_module
from app.services import pr_analysis_service as pr_analysis_module
from app.services import rag_service as rag_module
from app.services import review_memory_service as mem_module
from app.services.embedding_service import EmbeddingService
from app.services.auth_service import auth_service
from app.services.github_service import github_services
from app.services.pr_analysis_service import analysis_service
from app.services.review_history_service import review_history_service


@pytest.fixture
def client_and_db(monkeypatch):
    emb = EmbeddingService()
    monkeypatch.setattr(
        emb, "resolve_provider_and_model", lambda: ("local", "local-hash-128")
    )
    monkeypatch.setattr(emb_module, "embedding_service", emb)
    monkeypatch.setattr(rag_module, "embedding_service", emb)
    monkeypatch.setattr(mem_module, "embedding_service", emb)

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
    monkeypatch.setattr(
        github_services,
        "get_authenticated_user",
        lambda: {"github_user_id": 101, "username": "alice"},
    )

    db = session_local()
    try:
        alice = User(github_user_id=101, username="alice")
        bob = User(github_user_id=202, username="bob")
        db.add_all([alice, bob])
        db.flush()

        repo_alice = Repository(
            user_id=alice.id,
            github_repo_id=1001,
            name="demo",
            full_name="alice/demo",
            html_url="https://github.com/alice/demo",
        )
        repo_bob = Repository(
            user_id=bob.id,
            github_repo_id=2002,
            name="secret",
            full_name="bob/secret",
            html_url="https://github.com/bob/secret",
        )
        db.add_all([repo_alice, repo_bob])
        db.commit()
        db.refresh(repo_alice)
        db.refresh(repo_bob)

        token = auth_service.create_access_token(alice)
        with TestClient(app) as client:
            client.headers.update({"Authorization": f"Bearer {token}"})
            yield client, db, repo_alice, repo_bob
    finally:
        db.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)


def test_intelligence_context_architecture_search_and_cross_file_endpoints(
    client_and_db, monkeypatch
):
    client, _db, repo_alice, repo_bob = client_and_db

    files_payload = [
        {
            "file_path": "app/services/auth_service.py",
            "language": "Python",
            "content": (
                "def check_token(token: str, strict: bool) -> bool:\n"
                "    return len(token) > 5 and strict\n"
            ),
        },
        {
            "file_path": "app/routes/login.py",
            "language": "Python",
            "content": (
                "from app.services.auth_service import check_token\n\n"
                "def login_endpoint(token: str):\n"
                "    return check_token(token)\n"
            ),
        },
    ]

    # 1. POST /intelligence/context + RAG indexing
    ctx_resp = client.post(
        "/intelligence/context",
        json={
            "repository": "alice/demo",
            "branch": "main",
            "commit_sha": "sha-intel-1",
            "files": files_payload,
            "index_for_rag": True,
        },
    )
    assert ctx_resp.status_code == 200
    ctx_json = ctx_resp.json()
    assert ctx_json["repository"] == "alice/demo"
    assert "app/services/auth_service.py" in ctx_json["dependency_graph"]["edges"]["app/routes/login.py"]

    # 2. POST /intelligence/search strictly scoped to repo & commit
    search_resp = client.post(
        "/intelligence/search",
        json={
            "repository_id": repo_alice.id,
            "commit_sha": "sha-intel-1",
            "query": "check token",
            "files": files_payload,
            "top_k": 4,
        },
    )
    assert search_resp.status_code == 200
    search_json = search_resp.json()
    assert search_json["repository_name"] == "alice/demo"
    assert search_json["total"] >= 1
    assert search_json["results"][0]["file_path"] == "app/services/auth_service.py"

    # Ownership check blocks searching Bob's repo ID
    forbidden_search = client.post(
        "/intelligence/search",
        json={
            "repository_id": repo_bob.id,
            "commit_sha": "sha-intel-1",
            "query": "token",
        },
    )
    assert forbidden_search.status_code == 404

    # 3. GET /intelligence/repositories/{id}/architecture
    monkeypatch.setattr(
        github_services,
        "get_repository_snapshot",
        lambda owner, repo_name, branch_name="main": {
            "full_name": f"{owner}/{repo_name}",
            "branch": branch_name,
            "commit_sha": "sha-arch-1",
            "files": files_payload,
            "manifests": [],
        },
    )
    arch_resp = client.get(f"/intelligence/repositories/{repo_alice.id}/architecture")
    assert arch_resp.status_code == 200
    arch_json = arch_resp.json()
    assert arch_json["full_name"] == "alice/demo"
    assert arch_json["dependency_edges_count"] == 1
    assert arch_json["conventions"]["architectural_pattern"] != ""

    assert (
        client.get(f"/intelligence/repositories/{repo_bob.id}/architecture").status_code
        == 404
    )

    # 4. POST /intelligence/cross-file-review
    cf_resp = client.post(
        "/intelligence/cross-file-review",
        json={
            "repository": "alice/demo",
            "commit_sha": "sha-intel-1",
            "files": files_payload,
            "focus_files": ["app/routes/login.py"],
        },
    )
    assert cf_resp.status_code == 200
    cf_json = cf_resp.json()
    assert len(cf_json["cross_file_findings"]) >= 1
    assert cf_json["cross_file_findings"][0]["finding_type"] == "signature_mismatch"


def test_multi_agent_route_jobs_flag_pr_service_history_memory_and_openai_provider(
    client_and_db, monkeypatch
):
    client, db, repo_alice, _repo_bob = client_and_db

    monkeypatch.setattr(graph_module, "code_analyzer_node", lambda state: {"static_findings": []})
    monkeypatch.setattr(graph_module, "test_generator_node", lambda state: {"generated_tests": []})
    monkeypatch.setattr(
        graph_module,
        "test_executor_node",
        lambda state: {"test_execution_results": {"status": "skipped"}},
    )
    monkeypatch.setattr(pr_analysis_module, "graph", graph_module.build_review_graph())

    # 1. POST /review/multi-agent executes multi-agent graph cleanly
    ma_resp = client.post(
        "/review/multi-agent",
        json={
            "repository": "alice/demo",
            "commit_sha": "sha-ma",
            "use_llm": False,
            "files": [
                {
                    "file_path": "app/bad.py",
                    "language": "Python",
                    "content": "import yaml\ndef load_cfg(x):\n    return yaml.load(x)\n",
                }
            ],
        },
    )
    assert ma_resp.status_code == 200
    ma_report = ma_resp.json()
    assert ma_report["status"] == "completed"
    assert ma_report["agent_execution"]["succeeded_agents"] == 4
    assert any("yaml.load" in f["title"] for f in ma_report["ai_findings"])

    # Avoid unbound monkeypatch interference with direct route module cache
    assert review_route.router.prefix == "/review"

    # 2. Job submission forwards enable_multi_agent when True
    enqueued: list[dict] = []
    monkeypatch.setattr(
        jobs_route.repository_review_task,
        "apply_async",
        lambda *, kwargs, task_id: enqueued.append(kwargs),
    )
    job_resp = client.post(
        "/jobs/repository-review",
        json={
            "owner": "alice",
            "repo_name": "demo",
            "branch": "main",
            "enable_multi_agent": True,
        },
    )
    assert job_resp.status_code == 202
    assert enqueued[0]["enable_multi_agent"] is True

    # 3. PRAnalysisService supports multi-agent mode cleanly
    pr_res = analysis_service.analyze_pull_request(
        {
            "owner": "alice",
            "repo_name": "demo",
            "full_name": "alice/demo",
            "head_branch": "feat/security",
            "head_sha": "sha-pr-1",
            "changed_files": [
                {
                    "filename": "app/bad.py",
                    "status": "modified",
                    "patch": "@@ -1,3 +1,3 @@\n+import yaml\n+def load_cfg(x):\n+    return yaml.load(x)\n",
                    "content": "import yaml\ndef load_cfg(x):\n    return yaml.load(x)\n",
                }
            ],
        },
        enable_multi_agent=True,
        repository_id=repo_alice.id,
        db=db,
        use_llm=False,
    )
    assert pr_res["report"]["agent_execution"]["succeeded_agents"] == 4

    # 4. Saving repository review automatically records ReviewMemory
    saved = review_history_service.save_repository_review(
        db=db,
        repository=repo_alice,
        branch="main",
        commit_sha="sha-save-1",
        report=ma_report,
    )
    assert saved["review_id"] >= 1
    assert db.query(ReviewMemory).filter(ReviewMemory.repository_id == repo_alice.id).count() >= 1

    # 5. OpenAI LLM provider configuration in get_llm()
    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "LLM_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test-fake-key-1234")
    llm_obj = llm_module.get_llm()
    assert llm_obj is not None
