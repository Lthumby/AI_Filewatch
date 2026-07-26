from __future__ import annotations

import json
from pathlib import Path

import pytest

from file_watch import classifier as classifier_module
from file_watch.classifier import OllamaClassifier
from file_watch.interfaces import AnalysisRecord


def _record(path: Path, text: str = "") -> AnalysisRecord:
    return AnalysisRecord(
        path=path,
        mime_type="application/octet-stream",
        size_bytes=0,
        extracted_text=text,
        metadata={"suffix": path.suffix.lower().lstrip(".")},
    )


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def test_returns_none_when_requests_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(classifier_module, "requests", None)
    clf = OllamaClassifier()

    result = clf.classify(_record(Path("/inbox/mystery.pdf")), "Documents")

    assert result is None


def test_returns_none_when_ollama_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            raise ConnectionError("connection refused")

    monkeypatch.setattr(classifier_module, "requests", _FakeRequests)
    clf = OllamaClassifier()

    result = clf.classify(_record(Path("/inbox/mystery.pdf")), "Documents")

    assert result is None


def test_returns_suggestion_on_successful_classification(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"subfolder": "Work/Meetings", "confidence": 0.87, "reason": "reads like meeting notes"}

    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            return _FakeResponse({"response": json.dumps(payload)})

    monkeypatch.setattr(classifier_module, "requests", _FakeRequests)
    clf = OllamaClassifier()

    result = clf.classify(
        _record(Path("/inbox/notes.pdf"), text="Q3 planning meeting agenda..."), "Documents"
    )

    assert result is not None
    assert result.subfolder == "Work/Meetings"
    assert result.confidence == pytest.approx(0.87)
    assert result.reason == "reads like meeting notes"


def test_returns_suggestion_with_empty_subfolder_when_none_warranted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"subfolder": "", "confidence": 0.6, "reason": "generic document"}

    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            return _FakeResponse({"response": json.dumps(payload)})

    monkeypatch.setattr(classifier_module, "requests", _FakeRequests)
    clf = OllamaClassifier()

    result = clf.classify(_record(Path("/inbox/mystery.pdf")), "Documents")

    assert result is not None
    assert result.subfolder == ""


def test_returns_none_when_subfolder_field_is_missing_or_not_a_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            return _FakeResponse({"response": json.dumps({"confidence": 0.5})})

    monkeypatch.setattr(classifier_module, "requests", _FakeRequests)
    clf = OllamaClassifier()

    result = clf.classify(_record(Path("/inbox/mystery.pdf")), "Documents")

    assert result is None


def test_returns_none_on_malformed_json_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            return _FakeResponse({"response": "not valid json"})

    monkeypatch.setattr(classifier_module, "requests", _FakeRequests)
    clf = OllamaClassifier()

    result = clf.classify(_record(Path("/inbox/mystery.pdf")), "Documents")

    assert result is None


def test_prompt_mentions_the_category_and_asks_for_a_relative_subfolder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = {}

    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            captured["prompt"] = kwargs["json"]["prompt"]
            return _FakeResponse({"response": json.dumps({"subfolder": ""})})

    monkeypatch.setattr(classifier_module, "requests", _FakeRequests)
    clf = OllamaClassifier()

    clf.classify(_record(Path("/inbox/mystery.pdf")), "Documents")

    assert "Documents" in captured["prompt"]
    assert "relative" in captured["prompt"].lower()


def test_prompt_falls_back_to_vision_description_when_ocr_found_no_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A screenshot OCR couldn't read anything from still has a
    vision-model description (see analyzer.py) -- that must reach the
    subfolder-suggestion prompt too, not just the search index, or
    vision-only images never get content-aware subfolder placement."""
    captured = {}

    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            captured["prompt"] = kwargs["json"]["prompt"]
            return _FakeResponse({"response": json.dumps({"subfolder": ""})})

    monkeypatch.setattr(classifier_module, "requests", _FakeRequests)
    clf = OllamaClassifier()

    screenshot = AnalysisRecord(
        path=Path("/inbox/screenshot.png"),
        mime_type="image/png",
        size_bytes=0,
        extracted_text=None,  # OCR found nothing
        metadata={
            "suffix": "png",
            "vision_description": "A settings dialog showing dark mode toggled on",
        },
    )
    clf.classify(screenshot, "Images")

    assert "settings dialog" in captured["prompt"].lower()
