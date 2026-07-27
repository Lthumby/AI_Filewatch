from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from file_watch import analyzer as analyzer_module
from file_watch.analyzer import Analyzer, _resolve_tesseract_cmd


def test_plain_text_extraction(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("hello from a text file")

    record = Analyzer().analyze(path)

    assert record.mime_type == "text/plain"
    assert record.extracted_text == "hello from a text file"


def test_pdf_text_extraction(tmp_path: Path) -> None:
    path = tmp_path / "report.pdf"
    c = canvas.Canvas(str(path))
    c.drawString(100, 750, "hello from a real pdf")
    c.save()

    record = Analyzer().analyze(path)

    assert record.mime_type == "application/pdf"
    assert record.extracted_text is not None
    assert "hello from a real pdf" in record.extracted_text


def test_zip_contents_are_listed_as_metadata(tmp_path: Path) -> None:
    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("a.txt", "one")
        zf.writestr("nested/b.txt", "two")

    record = Analyzer().analyze(path)

    assert record.mime_type == "application/zip"
    assert set(record.metadata["archive_contents"]) == {"a.txt", "nested/b.txt"}


def test_image_ocr_degrades_gracefully(tmp_path: Path) -> None:
    """Whether or not the `ocr` extra / tesseract binary is installed,
    a file that isn't a decodable image must never raise — OCR is
    best-effort, per the local-first "missing model degrades gracefully"
    principle.
    """
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"not actually a jpeg")

    record = Analyzer().analyze(path)

    assert record.mime_type == "image/jpeg"
    assert record.extracted_text is None


class _FakeVision:
    def __init__(self, description: str | None) -> None:
        self._description = description
        self.calls: list[Path] = []

    def describe(self, path: Path) -> str | None:
        self.calls.append(path)
        return self._description


def test_vision_fills_in_when_ocr_finds_no_text(tmp_path: Path) -> None:
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"not actually a jpeg")
    vision = _FakeVision("a red square on a white background")

    record = Analyzer(vision=vision).analyze(path)

    assert vision.calls == [path]
    assert record.metadata["vision_description"] == "a red square on a white background"


def test_vision_is_not_called_without_being_configured(tmp_path: Path) -> None:
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"not actually a jpeg")

    record = Analyzer().analyze(path)  # no vision passed in

    assert "vision_description" not in record.metadata


def test_vision_is_skipped_for_non_images(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("hello")
    vision = _FakeVision("should never be called")

    Analyzer(vision=vision).analyze(path)

    assert vision.calls == []


def test_vision_is_skipped_for_gifs(tmp_path: Path) -> None:
    """Live testing against real reaction/meme GIFs showed the vision
    model isn't just unhelpful on animated GIFs but actively unreliable
    (sometimes empty, sometimes a confident hallucination unrelated to
    the image, reproduced identically whether given the raw GIF bytes or
    a properly-decoded static frame). Skipping it saves a real inference
    call for output that isn't usable anyway."""
    path = tmp_path / "reaction.gif"
    path.write_bytes(b"not actually a gif")
    vision = _FakeVision("should never be called")

    record = Analyzer(vision=vision).analyze(path)

    assert vision.calls == []
    assert "vision_description" not in record.metadata


def test_resolve_tesseract_cmd_prefers_path_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analyzer_module.shutil, "which", lambda name: "/usr/bin/tesseract")

    assert _resolve_tesseract_cmd() == "/usr/bin/tesseract"


def test_resolve_tesseract_cmd_falls_back_to_homebrew_location_when_not_on_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A launchd service's PATH is a bare /usr/bin:/bin:/usr/sbin:/sbin --
    it won't find a Homebrew install via shutil.which, even though an
    interactive shell (with a richer PATH) would. This is exactly the gap
    that made OCR silently do nothing in the live service despite
    tesseract being installed and working fine from the terminal."""
    monkeypatch.setattr(analyzer_module.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        analyzer_module.Path, "exists", lambda self: str(self) == "/opt/homebrew/bin/tesseract"
    )

    assert _resolve_tesseract_cmd() == "/opt/homebrew/bin/tesseract"


def test_resolve_tesseract_cmd_returns_none_when_nowhere_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analyzer_module.shutil, "which", lambda name: None)
    monkeypatch.setattr(analyzer_module.Path, "exists", lambda self: False)

    assert _resolve_tesseract_cmd() is None
