"""M2 — turns a raw file into a structured, searchable analysis record.

Covers MIME type, size, plain-text content, PDF text, zip contents, and
image OCR. Vision (M5) later extends this same seam for photos/screenshots
that aren't plain OCR targets. Per the "local-first by default" principle,
a missing OCR dependency or `tesseract` binary degrades to no extracted
text rather than crashing the pipeline.
"""

from __future__ import annotations

import logging
import mimetypes
import shutil
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

from file_watch.interfaces import AnalysisRecord

if TYPE_CHECKING:
    from file_watch.vision import OllamaVisionAnalyzer

logger = logging.getLogger(__name__)

TEXT_PREVIEW_LIMIT = 10_000  # bytes
PDF_MIME = "application/pdf"
ZIP_MIME = "application/zip"
GIF_MIME = "image/gif"

# pytesseract shells out to `tesseract` by name, resolved via PATH. A
# launchd service's PATH defaults to a bare /usr/bin:/bin:/usr/sbin:/sbin
# -- it doesn't include a Homebrew install, so OCR would silently degrade
# to "unavailable" in the actual running service even with tesseract
# installed and working fine in an interactive shell (which has a much
# richer PATH). Falling back to the common Homebrew locations makes OCR
# work regardless of how narrowly the calling process's PATH is set up.
_TESSERACT_FALLBACK_PATHS = ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract")


def _resolve_tesseract_cmd() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in _TESSERACT_FALLBACK_PATHS:
        if Path(candidate).exists():
            return candidate
    return None


class Analyzer:
    def __init__(self, vision: "OllamaVisionAnalyzer | None" = None) -> None:
        """`vision`, if given, describes images OCR found no text in
        (photos, receipts, IDs — see the M5 vision goal). Left as None,
        analysis stays fully local and network-free, same as before M5."""
        self._vision = vision

    def analyze(self, path: Path) -> AnalysisRecord:
        stat = path.stat()
        mime_type, _ = mimetypes.guess_type(path.name)
        mime_type = mime_type or "application/octet-stream"
        metadata: dict = {"suffix": path.suffix.lower().lstrip(".")}

        if mime_type.startswith("text/"):
            extracted_text = self._extract_plain_text(path)
        elif mime_type == PDF_MIME:
            extracted_text = self._extract_pdf_text(path)
        elif mime_type.startswith("image/"):
            extracted_text = self._extract_image_text(path)
        else:
            extracted_text = None

        if mime_type == ZIP_MIME:
            metadata["archive_contents"] = self._list_zip_contents(path)

        # GIF excluded: the vision model only ever sees one static frame of
        # an animated image, and testing against real reaction/meme GIFs
        # showed it's not just unhelpful there but actively unreliable --
        # sometimes an empty response, sometimes a confident hallucination
        # unrelated to the image (verified: the exact same wrong answer for
        # both the raw GIF bytes and a properly-decoded static PNG frame,
        # ruling out a format/decoding bug -- the model just isn't good at
        # this content). Skipping it saves a real inference call for output
        # that wasn't usable anyway, which matters for a tool meant to run
        # unattended and stay light on resources.
        if (
            mime_type.startswith("image/")
            and mime_type != GIF_MIME
            and not extracted_text
            and self._vision is not None
        ):
            description = self._vision.describe(path)
            if description is not None:
                metadata["vision_description"] = description

        return AnalysisRecord(
            path=path,
            mime_type=mime_type,
            size_bytes=stat.st_size,
            extracted_text=extracted_text,
            metadata=metadata,
        )

    def _extract_plain_text(self, path: Path) -> str | None:
        try:
            with path.open("r", errors="replace") as f:
                return f.read(TEXT_PREVIEW_LIMIT)
        except OSError:
            return None

    def _extract_pdf_text(self, path: Path) -> str | None:
        try:
            from pypdf import PdfReader
        except ImportError:
            logger.warning("pypdf not installed; skipping PDF text extraction for %s", path)
            return None

        try:
            reader = PdfReader(path)
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
            return text[:TEXT_PREVIEW_LIMIT] or None
        except Exception:
            logger.warning("failed to extract PDF text from %s", path, exc_info=True)
            return None

    def _extract_image_text(self, path: Path) -> str | None:
        try:
            import pytesseract
            from PIL import Image
        except ImportError:
            logger.info(
                "OCR extras not installed (pip install '.[ocr]'); skipping OCR for %s", path
            )
            return None

        tesseract_cmd = _resolve_tesseract_cmd()
        if tesseract_cmd is None:
            logger.info(
                "tesseract binary not found (checked PATH and common Homebrew "
                "locations); skipping OCR for %s",
                path,
            )
            return None
        pytesseract.pytesseract.tesseract_cmd = tesseract_cmd

        try:
            with Image.open(path) as image:
                text = pytesseract.image_to_string(image)
            return text.strip()[:TEXT_PREVIEW_LIMIT] or None
        except Exception:
            # Covers any remaining decode error -- OCR is best-effort, never fatal.
            logger.warning("OCR unavailable or failed for %s", path, exc_info=True)
            return None

    def _list_zip_contents(self, path: Path) -> list[str]:
        try:
            with zipfile.ZipFile(path) as zf:
                return zf.namelist()
        except (OSError, zipfile.BadZipFile):
            logger.warning("failed to read zip contents of %s", path, exc_info=True)
            return []
