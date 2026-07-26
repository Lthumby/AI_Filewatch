"""M5 — describes images OCR couldn't extract text from (photos,
screenshots without much text, etc.) using a local Ollama vision model.

Same graceful-degradation contract as classifier.py / embeddings.py:
missing `requests`, an unreachable Ollama, or any failure resolves to
None, never a crash — a photo just doesn't get a description, and the
Analyzer still returns everything else it found.
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "moondream"
DEFAULT_HOST = "http://localhost:11434"
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_PROMPT = (
    "Describe this image in a few sentences, including any visible text, "
    "so it can be organized and searched later."
)


class OllamaVisionAnalyzer:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        host: str = DEFAULT_HOST,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.model = model
        self._host = host.rstrip("/")
        self._timeout = timeout

    def describe(self, image_path: Path) -> str | None:
        if requests is None:
            logger.info(
                "requests not installed (pip install '.[intelligence]'); "
                "skipping vision description for %s",
                image_path,
            )
            return None

        try:
            image_b64 = base64.b64encode(image_path.read_bytes()).decode()
            response = requests.post(
                f"{self._host}/api/generate",
                json={
                    "model": self.model,
                    "prompt": DEFAULT_PROMPT,
                    "images": [image_b64],
                    "stream": False,
                },
                timeout=self._timeout,
            )
            response.raise_for_status()
            return response.json()["response"].strip() or None
        except Exception:
            logger.warning(
                "vision description unavailable for %s (model=%s)",
                image_path,
                self.model,
                exc_info=True,
            )
            return None
