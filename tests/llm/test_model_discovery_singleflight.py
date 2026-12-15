from __future__ import annotations

import threading
import time

import httpx

from app.config import settings
from app.services.llm.providers.groq import GroqProvider


def test_concurrent_groq_model_validation_is_single_flight(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY", "gsk_" + "x" * 30)
    monkeypatch.setattr(settings, "GROQ_VALIDATE_MODELS", True)
    calls = 0
    lock = threading.Lock()

    def transport(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        with lock:
            calls += 1
        time.sleep(0.02)
        return httpx.Response(
            200,
            json={"data": [{"id": "openai/gpt-oss-20b", "active": True}]},
            request=request,
        )

    provider = GroqProvider(http_transport=httpx.MockTransport(transport))
    results: list[tuple[bool, str | None]] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(provider.validate_model("openai/gpt-oss-20b"))
        )
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls == 1
    assert results == [(True, None)] * 4
