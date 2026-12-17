import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models import CodeChunk
from app.services import embedding_service as emb_module
from app.services.code_chunker import CodeChunker
from app.services.embedding_service import EmbeddingService
from app.services.rag_service import PostgresVectorStore, RAGService
from app.services.repository_context_service import RepositoryContextService


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")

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
    session = session_local()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def test_code_chunker_preserves_ast_metadata_and_line_ranges():
    chunker = CodeChunker(max_chunk_lines=50, overlap_lines=5)
    code = (
        "import os\n\n"
        "class AuthService:\n"
        "    def verify_token(self, token: str) -> bool:\n"
        "        return bool(token)\n\n"
        "def helper() -> str:\n"
        "    return os.getcwd()\n"
    )
    chunks = chunker.chunk_file(
        repository_name="octocat/demo",
        branch="main",
        commit_sha="sha111",
        file_path="app/auth.py",
        language="Python",
        content=code,
    )

    fn_chunks = {c.function_name: c for c in chunks if c.function_name}
    assert "verify_token" in fn_chunks
    assert fn_chunks["verify_token"].class_name == "AuthService"
    assert fn_chunks["verify_token"].start_line == 4
    assert fn_chunks["verify_token"].end_line == 5
    assert fn_chunks["verify_token"].repository_name == "octocat/demo"
    assert fn_chunks["verify_token"].commit_sha == "sha111"

    assert "helper" in fn_chunks
    assert fn_chunks["helper"].class_name is None


def test_embedding_cache_and_incremental_commit_indexing(db_session, monkeypatch):
    emb = EmbeddingService()
    monkeypatch.setattr(emb_module, "embedding_service", emb)
    from app.services import rag_service as rag_module

    monkeypatch.setattr(rag_module, "embedding_service", emb)

    embed_calls = {"count": 0}
    original_gen = emb._generate_embeddings

    def _counting_gen(provider, model, texts):
        embed_calls["count"] += len(texts)
        return original_gen("local", "local-hash-128", texts)

    monkeypatch.setattr(emb, "_generate_embeddings", _counting_gen)
    monkeypatch.setattr(
        emb,
        "resolve_provider_and_model",
        lambda: ("local", "local-hash-128"),
    )

    rag = RAGService(store=PostgresVectorStore())

    files_v1 = [
        {
            "file_path": "app/auth.py",
            "language": "Python",
            "content": "def verify_jwt(token: str) -> bool:\n    return len(token) > 10\n",
        },
        {
            "file_path": "app/math.py",
            "language": "Python",
            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
        },
    ]

    stats1 = rag.index_files(
        repository_name="octocat/demo",
        branch="main",
        commit_sha="commit_v1",
        files=files_v1,
        db=db_session,
    )
    assert stats1["indexed_chunks"] == 2
    assert stats1["embedded_chunks"] == 2
    assert embed_calls["count"] == 2

    # Incremental update: app/auth.py unchanged, app/math.py modified.
    stats2 = rag.index_incremental_commit(
        repository_name="octocat/demo",
        branch="main",
        base_commit_sha="commit_v1",
        new_commit_sha="commit_v2",
        changed_files=[
            {
                "file_path": "app/math.py",
                "language": "Python",
                "content": "def multiply(a: int, b: int) -> int:\n    return a * b\n",
            }
        ],
        db=db_session,
    )
    assert stats2["carried_chunks"] == 1
    assert stats2["embedded_chunks"] == 1
    assert embed_calls["count"] == 3  # Only math.py was re-embedded!


def test_rag_semantic_search_enforces_repo_and_commit_isolation(db_session, monkeypatch):
    emb = EmbeddingService()
    monkeypatch.setattr(emb, "resolve_provider_and_model", lambda: ("local", "local-hash-128"))
    monkeypatch.setattr(emb_module, "embedding_service", emb)

    # Ensure rag_service uses our monkeypatched embedding_service
    from app.services import rag_service as rag_module
    monkeypatch.setattr(rag_module, "embedding_service", emb)

    rag = RAGService(store=PostgresVectorStore())

    rag.index_files(
        repository_name="octocat/alpha",
        branch="main",
        commit_sha="aaa111",
        files=[
            {
                "file_path": "app/security.py",
                "language": "Python",
                "content": "def sanitize_sql(query: str) -> str:\n    return query.strip()\n",
            },
            {
                "file_path": "app/ui.py",
                "language": "Python",
                "content": "def render_button(label: str) -> str:\n    return f'<button>{label}</button>'\n",
            },
        ],
        db=db_session,
    )

    # Different commit & different repo must stay strictly isolated.
    rag.index_files(
        repository_name="octocat/alpha",
        branch="main",
        commit_sha="bbb222",
        files=[
            {
                "file_path": "app/future_only.py",
                "language": "Python",
                "content": "def sanitize_sql_v2(query: str) -> str:\n    return query\n",
            }
        ],
        db=db_session,
    )
    rag.index_files(
        repository_name="bob/beta",
        branch="main",
        commit_sha="aaa111",
        files=[
            {
                "file_path": "secret_other_repo.py",
                "language": "Python",
                "content": "def sanitize_sql_secret(query: str) -> str:\n    return query\n",
            }
        ],
        db=db_session,
    )

    results = rag.search(
        repository_name="octocat/alpha",
        commit_sha="aaa111",
        query="sanitize sql query",
        top_k=5,
        db=db_session,
    )
    assert len(results) == 2
    assert results[0].file_path == "app/security.py"
    assert all(r.repository_name == "octocat/alpha" and r.commit_sha == "aaa111" for r in results)

    # Related context prioritizes dependency-linked modules.
    ctx = RepositoryContextService().build_context_from_files(
        repository="octocat/alpha",
        branch="main",
        commit_sha="aaa111",
        files=[
            {
                "file_path": "app/routes.py",
                "language": "Python",
                "content": "from app.security import sanitize_sql\n",
            },
            {
                "file_path": "app/security.py",
                "language": "Python",
                "content": "def sanitize_sql(query: str) -> str:\n    return query.strip()\n",
            },
        ],
    )
    related = rag.retrieve_related_context(
        ctx=ctx,
        focus_files=["app/routes.py"],
        query="sanitize",
        top_k=2,
        db=db_session,
    )
    assert related[0].file_path == "app/security.py"
    assert db_session.query(CodeChunk).count() == 4


def test_embedding_service_defaults_to_ollama_nomic_embed_text_latest(monkeypatch):
    monkeypatch.setattr(emb_module.settings, "EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setattr(emb_module.settings, "EMBEDDING_MODEL", "nomic-embed-text:latest")

    emb = EmbeddingService()
    assert emb.resolve_provider_and_model() == ("ollama", "nomic-embed-text:latest")

    monkeypatch.setattr(emb_module.settings, "EMBEDDING_MODEL", "  ")
    assert emb.resolve_provider_and_model() == ("ollama", "nomic-embed-text:latest")


def test_embedding_service_calls_ollama_embed_with_nomic_model(monkeypatch):
    import ollama

    recorded: dict[str, object] = {}

    class _FakeClient:
        def __init__(self, host: str, timeout: float):
            recorded["host"] = host
            recorded["timeout"] = timeout

        def embed(self, *, model: str, input: list[str]):
            recorded["model"] = model
            recorded["input"] = input
            return {"embeddings": [[3.0, 4.0]]}

    monkeypatch.setattr(ollama, "Client", _FakeClient)
    monkeypatch.setattr(emb_module.settings, "EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setattr(emb_module.settings, "EMBEDDING_MODEL", "nomic-embed-text:latest")

    emb = EmbeddingService()
    vectors, model = emb.embed_texts(["def hello(): return 1"])

    assert model == "nomic-embed-text:latest"
    assert recorded["host"] == emb_module.settings.OLLAMA_BASE_URL
    assert recorded["model"] == "nomic-embed-text:latest"
    assert recorded["input"] == ["def hello(): return 1"]
    assert vectors == [[0.6, 0.8]]
