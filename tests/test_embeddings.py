from __future__ import annotations

import pytest

from file_watch import embeddings as embeddings_module
from file_watch.embeddings import OllamaEmbedder


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def test_returns_none_when_requests_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embeddings_module, "requests", None)
    embedder = OllamaEmbedder()

    assert embedder.embed("hello") is None


def test_returns_none_for_blank_text() -> None:
    embedder = OllamaEmbedder()

    assert embedder.embed("   ") is None


def test_returns_none_when_ollama_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            raise ConnectionError("connection refused")

    monkeypatch.setattr(embeddings_module, "requests", _FakeRequests)
    embedder = OllamaEmbedder()

    assert embedder.embed("hello") is None


def test_returns_vector_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            return _FakeResponse({"embedding": [0.1, 0.2, 0.3]})

    monkeypatch.setattr(embeddings_module, "requests", _FakeRequests)
    embedder = OllamaEmbedder()

    assert embedder.embed("hello") == [0.1, 0.2, 0.3]
