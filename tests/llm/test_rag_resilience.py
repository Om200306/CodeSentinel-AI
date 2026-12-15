from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agents import graph as graph_module
from app.agents.nodes import test_executor
from app.config import settings
from app.core.metrics import metrics_registry
from app.services import embedding_service as emb_module
from app.services.embedding_service import EmbeddingService
from app.services.rag_service import InMemoryVectorStore, RAGService


def test_embedding_service_batches_deduplicates_and_rejects_groq(monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "groq")
    emb = EmbeddingService()
    with pytest.raises(ValueError, match="Groq chat models do not support embedding"):
        emb.resolve_provider_and_model()

    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "local")
    monkeypatch.setattr(settings, "EMBEDDING_BATCH_SIZE", 2)

    batches_seen: list[int] = []
    orig_gen = emb._generate_embeddings

    def _counting_gen(provider, model, texts):
        batches_seen.append(len(texts))
        return orig_gen(provider, model, texts)

    monkeypatch.setattr(emb, "_generate_embeddings", _counting_gen)

    # 5 items with 1 duplicate -> 4 unique items -> 2 batches of size 2
    vectors, model = emb.embed_texts(
        ["def a(): pass", "def b(): pass", "def a(): pass", "def c(): pass", "def d(): pass"],
        cache_keys=["k1", "k2", "k1", "k3", "k4"],
    )
    assert len(vectors) == 5
    assert vectors[0] == vectors[2]
    assert batches_seen == [2, 2]
    assert model.startswith("local-hash-")


def test_rag_indexing_timeout_degrades_gracefully_without_second_embed_call(monkeypatch):
    metrics_registry.reset()
    monkeypatch.setattr(settings, "RAG_ENABLED", True)
    monkeypatch.setattr(settings, "RAG_INDEXING_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "nomic-embed-text:latest")
    monkeypatch.setattr(settings, "EMBEDDING_BATCH_SIZE", 1)

    emb = EmbeddingService()
    monkeypatch.setattr(
        emb,
        "_generate_embeddings",
        lambda *_args: (_ for _ in ()).throw(TimeoutError("Ollama embed timed out after 30s")),
    )
    monkeypatch.setattr(emb_module, "embedding_service", emb)
    from app.services import rag_service as rag_mod

    monkeypatch.setattr(rag_mod, "embedding_service", emb)

    rag = RAGService(store=InMemoryVectorStore())
    with pytest.raises(TimeoutError):
        rag.index_files(
            repository_name="octocat/demo",
            branch="main",
            commit_sha="sha-timeout",
            files=[{"file_path": "app/a.py", "language": "Python", "content": "def x():\n    return 1\n"}],
        )

    prom = metrics_registry.render_prometheus()
    assert 'codesentinel_rag_indexing_total{status="timeout"} 1' in prom

    # Now verify coordinator skips retrieval if rag_status already marked fallback_non_rag,
    # and report_generator records degraded RAG coverage.
    retrieve_calls = {"count": 0}
    monkeypatch.setattr(
        rag_mod.rag_service,
        "retrieve_related_context",
        lambda **_kw: retrieve_calls.__setitem__("count", retrieve_calls["count"] + 1) or [],
    )
    monkeypatch.setattr(graph_module, "code_analyzer_node", lambda _st: {"static_findings": []})
    monkeypatch.setattr(graph_module, "test_generator_node", lambda _st: {"generated_tests": []})
    monkeypatch.setattr(
        test_executor,
        "PythonDockerTestRunner",
        lambda: SimpleNamespace(run_tests=lambda files, generated_tests: {"status": "passed"}),
    )

    compiled = graph_module.build_multi_agent_review_graph(sequential_agents=True)
    result = graph_module.run_review_workflow(
        {
            "files": [
                {
                    "file_path": "app/a.py",
                    "language": "Python",
                    "content": "def x():\n    return 1\n",
                }
            ],
            "repository": "octocat/demo",
            "branch": "main",
            "commit_sha": "sha-timeout",
            "use_llm": False,
            "enable_multi_agent": True,
            "rag_status": {
                "status": "fallback_non_rag",
                "degraded": True,
                "reason": "Ollama embed timed out after 30s",
            },
        },
        compiled_graph=compiled,
    )

    assert retrieve_calls["count"] == 0
    report = result["report"]
    assert report["rag_status"]["status"] == "fallback_non_rag"
    assert report["coverage"]["rag_degraded"] is True
    assert report["coverage"]["incomplete_coverage"] is True
    metrics_registry.reset()


def test_rag_removes_deleted_files_and_emits_stage_timings(monkeypatch):
    monkeypatch.setattr(settings, "RAG_ENABLED", True)
    monkeypatch.setattr(settings, "EMBEDDING_PROVIDER", "local")
    store = InMemoryVectorStore()
    rag = RAGService(store=store)
    files = [
        {"file_path": "app/keep.py", "language": "Python", "content": "def keep():\n    return 1\n"},
        {"file_path": "app/delete.py", "language": "Python", "content": "def gone():\n    return 2\n"},
    ]
    rag.index_files(repository_name="o/r", branch="main", commit_sha="same", files=files)
    rag.index_files(
        repository_name="o/r",
        branch="main",
        commit_sha="same",
        files=[files[0]],
    )
    assert {c.file_path for c in store.get_commit_chunks("o/r", "same")} == {"app/keep.py"}
    rendered = metrics_registry.render_prometheus()
    assert 'codesentinel_rag_indexing_stage_duration_seconds_count{stage="chunking",status="ok"}' in rendered
