from __future__ import annotations

import hashlib
import logging
import math
import re
import time

from app.config import settings

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_SPLIT_RE = re.compile(r"(?<!^)(?=[A-Z])")
LOCAL_EMBEDDING_DIM = 128


def _tokenize_code(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        for underscore_part in raw.split("_"):
            if not underscore_part:
                continue
            for camel_part in _CAMEL_SPLIT_RE.split(underscore_part):
                lowered = camel_part.lower()
                if len(lowered) >= 2:
                    tokens.append(lowered)
    return tokens


def _l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 0.0:
        return vector
    return [round(v / norm, 6) for v in vector]


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=False))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class EmbeddingService:
    """Configurable code embedding generator with batching and content-hash caching."""

    def __init__(self, max_cache_size: int = 5000):
        self._cache: dict[tuple[str, str], list[float]] = {}
        self._max_cache_size = max_cache_size
        self._clients: dict[tuple[str, str, float], object] = {}

    def resolve_provider_and_model(self) -> tuple[str, str]:
        """Resolve embedding provider/model from EMBEDDING_PROVIDER, EMBEDDING_MODEL, and EMBEDDING_API_KEY."""
        provider = (settings.EMBEDDING_PROVIDER or "auto").strip().lower()
        model = (settings.EMBEDDING_MODEL or "").strip()
        if provider == "auto":
            if settings.resolve_embedding_api_key("openai"):
                return "openai", model or "text-embedding-3-small"
            if settings.resolve_embedding_api_key("gemini"):
                return "gemini", model or "text-embedding-004"
            if settings.LLM_PROVIDER.strip().lower() == "ollama":
                return "ollama", model or "nomic-embed-text:latest"
            return "local", f"local-hash-{LOCAL_EMBEDDING_DIM}"

        if provider == "local":
            return "local", f"local-hash-{LOCAL_EMBEDDING_DIM}"
        if provider == "groq":
            raise ValueError(
                "Groq chat models do not support embedding generation; configure EMBEDDING_PROVIDER=ollama, openai, gemini, or local."
            )
        if provider == "openai":
            return "openai", model or "text-embedding-3-small"
        if provider == "gemini":
            return "gemini", model or "text-embedding-004"
        if provider == "ollama":
            return "ollama", model or "nomic-embed-text:latest"
        return provider, model or "nomic-embed-text:latest"

    def embed_texts(
        self,
        texts: list[str],
        cache_keys: list[str] | None = None,
        *,
        batch_size: int | None = None,
        deadline_monotonic: float | None = None,
    ) -> tuple[list[list[float]], str]:
        if not texts:
            _, model = self.resolve_provider_and_model()
            return [], model

        provider, model = self.resolve_provider_and_model()
        keys = cache_keys or [
            hashlib.sha256(t.encode("utf-8")).hexdigest() for t in texts
        ]

        results: list[list[float] | None] = [None] * len(texts)
        missing_by_key: dict[str, tuple[str, list[int]]] = {}

        for idx, key in enumerate(keys):
            cached = self._cache.get((model, key))
            if cached is not None:
                results[idx] = cached
            elif key in missing_by_key:
                missing_by_key[key][1].append(idx)
            else:
                missing_by_key[key] = (texts[idx], [idx])

        if missing_by_key:
            unique_items = list(missing_by_key.items())
            effective_batch_size = max(
                1,
                int(batch_size if batch_size is not None else settings.EMBEDDING_BATCH_SIZE),
            )
            total_batches = math.ceil(len(unique_items) / effective_batch_size)

            for batch_num, offset in enumerate(range(0, len(unique_items), effective_batch_size), start=1):
                if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                    raise TimeoutError(
                        f"Embedding generation exceeded indexing deadline before batch {batch_num}/{total_batches}"
                    )

                batch_slice = unique_items[offset : offset + effective_batch_size]
                batch_keys = [item[0] for item in batch_slice]
                batch_texts = [item[1][0] for item in batch_slice]
                batch_started = time.monotonic()

                generated = self._generate_embeddings(provider, model, batch_texts)
                batch_ms = (time.monotonic() - batch_started) * 1000.0
                logger.info(
                    "Embedding batch %d/%d completed: provider=%s model=%s items=%d duration_ms=%.1f",
                    batch_num,
                    total_batches,
                    provider,
                    model,
                    len(batch_texts),
                    batch_ms,
                )

                for b_key, vector in zip(batch_keys, generated, strict=True):
                    self._store_cache(model, b_key, vector)
                    for target_idx in missing_by_key[b_key][1]:
                        results[target_idx] = vector

        return [v for v in results if v is not None], model

    def embed_query(self, query: str) -> tuple[list[float], str]:
        vectors, model = self.embed_texts([query])
        return vectors[0], model

    def _store_cache(self, model: str, key: str, vector: list[float]) -> None:
        if len(self._cache) >= self._max_cache_size:
            oldest = next(iter(self._cache))
            self._cache.pop(oldest, None)
        self._cache[(model, key)] = vector

    def _generate_embeddings(
        self,
        provider: str,
        model: str,
        texts: list[str],
    ) -> list[list[float]]:
        req_timeout = max(1.0, float(settings.EMBEDDING_REQUEST_TIMEOUT_SECONDS))

        if provider == "ollama":
            import ollama

            base_url = (
                settings.LLM_BASE_URL.strip()
                if (settings.LLM_PROVIDER or "").strip().lower() == "ollama" and settings.LLM_BASE_URL.strip()
                else settings.OLLAMA_BASE_URL
            )
            c_key = ("ollama", base_url, req_timeout)
            client = self._clients.get(c_key)
            if client is None:
                client = ollama.Client(host=base_url, timeout=req_timeout)
                self._clients[c_key] = client
            resp = client.embed(model=model, input=texts)  # type: ignore[attr-defined]
            return [_l2_normalize(list(vec)) for vec in resp["embeddings"]]

        if provider == "openai":
            from openai import OpenAI

            api_key = settings.resolve_embedding_api_key("openai")
            if not api_key:
                raise ValueError("EMBEDDING_API_KEY / OPENAI_API_KEY is not configured for OpenAI embeddings.")
            c_key = ("openai", hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12], req_timeout)
            client = self._clients.get(c_key)
            if client is None:
                client = OpenAI(api_key=api_key, timeout=req_timeout)
                self._clients[c_key] = client
            resp = client.embeddings.create(model=model, input=texts)  # type: ignore[attr-defined]
            return [_l2_normalize(list(item.embedding)) for item in resp.data]

        if provider == "gemini":
            import httpx

            api_key = settings.resolve_embedding_api_key("gemini")
            if not api_key:
                raise ValueError("EMBEDDING_API_KEY / GEMINI_API_KEY is not configured for Gemini embeddings.")
            base_url = (settings.GEMINI_BASE_URL or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
            url = f"{base_url}/models/{model}:batchEmbedContents"
            requests_payload = [
                {"model": f"models/{model}", "content": {"parts": [{"text": t}]}}
                for t in texts
            ]
            with httpx.Client(timeout=req_timeout) as client:
                resp = client.post(
                    url,
                    headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                    json={"requests": requests_payload},
                )
            if resp.status_code >= 400:
                raise RuntimeError(f"Gemini embedding API error HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            embeddings = data.get("embeddings") or []
            return [_l2_normalize(list(item.get("values") or [])) for item in embeddings]

        if provider == "local":
            return [self._local_hash_embedding(text) for text in texts]

        raise ValueError(f"Unsupported embedding provider: {provider}")

    @staticmethod
    def _local_hash_embedding(text: str) -> list[float]:
        vec = [0.0] * LOCAL_EMBEDDING_DIM
        tokens = _tokenize_code(text)
        if not tokens:
            return vec
        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % LOCAL_EMBEDDING_DIM
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign
        return _l2_normalize(vec)


embedding_service = EmbeddingService()
