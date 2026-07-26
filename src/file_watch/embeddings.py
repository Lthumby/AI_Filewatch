"""M5 — turns text into a vector via a local Ollama embedding model.

Same graceful-degradation contract as classifier.py: no `requests`, an
unreachable Ollama, or a bad response all resolve to None rather than
raising, so a missing embedding model just means "not indexed yet," never
a crash.
"""

from __future__ import annotations

import logging

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "nomic-embed-text"
DEFAULT_HOST = "http://localhost:11434"
DEFAULT_TIMEOUT_SECONDS = 10.0


class OllamaEmbedder:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        host: str = DEFAULT_HOST,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.model = model
        self._host = host.rstrip("/")
        self._timeout = timeout

    def embed(self, text: str) -> list[float] | None:
        if requests is None:
            logger.info(
                "requests not installed (pip install '.[intelligence]'); skipping embedding"
            )
            return None
        if not text.strip():
            return None

        try:
            response = requests.post(
                f"{self._host}/api/embeddings",
                json={"model": self.model, "prompt": text},
                timeout=self._timeout,
            )
            response.raise_for_status()
            return response.json()["embedding"]
        except Exception:
            logger.warning("embedding unavailable (model=%s)", self.model, exc_info=True)
            return None
