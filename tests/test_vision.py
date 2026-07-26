from __future__ import annotations

from pathlib import Path

import pytest

from file_watch import vision as vision_module
from file_watch.vision import OllamaVisionAnalyzer


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def test_returns_none_when_requests_not_installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(vision_module, "requests", None)
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"fake jpeg bytes")

    assert OllamaVisionAnalyzer().describe(image) is None


def test_returns_none_when_ollama_unreachable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            raise ConnectionError("connection refused")

    monkeypatch.setattr(vision_module, "requests", _FakeRequests)
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"fake jpeg bytes")

    assert OllamaVisionAnalyzer().describe(image) is None


def test_returns_description_on_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            return _FakeResponse({"response": "A red square on a white background."})

    monkeypatch.setattr(vision_module, "requests", _FakeRequests)
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"fake jpeg bytes")

    assert OllamaVisionAnalyzer().describe(image) == "A red square on a white background."


def test_returns_none_when_file_unreadable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            raise AssertionError("should not be called if the file can't be read")

    monkeypatch.setattr(vision_module, "requests", _FakeRequests)
    missing = tmp_path / "does_not_exist.jpg"

    assert OllamaVisionAnalyzer().describe(missing) is None
