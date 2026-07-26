"""M4 — suggests an optional subfolder *within* a category the Rule
Engine has already decided. Never chooses the category itself.

Calls a local Ollama server (no cloud calls, per the local-first
principle). Any failure — the `requests` extra not installed, Ollama not
running, an unparseable response — degrades to "no suggestion" (None)
rather than raising, so a missing model never blocks the pipeline; the
file simply stays in the category root.

Security note: this module returns the model's raw, untrusted text
unchanged (wrapped in `SubfolderSuggestion`). It performs no path
validation itself — `path_safety.validate_relative_subfolder()` is the
single, dedicated place that happens, applied by pipeline.py before the
suggestion is ever used to build a real path. The prompt below asks the
model nicely to avoid absolute paths and traversal, but that instruction
is not the security boundary; the validator is.
"""

from __future__ import annotations

import json
import logging

from file_watch.interfaces import AnalysisRecord, SubfolderSuggestion, best_available_text

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "qwen2.5"
DEFAULT_HOST = "http://localhost:11434"
DEFAULT_TIMEOUT_SECONDS = 10.0


class OllamaClassifier:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        host: str = DEFAULT_HOST,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._model = model
        self._host = host.rstrip("/")
        self._timeout = timeout

    def classify(
        self,
        record: AnalysisRecord,
        category: str,
        existing_subfolders: list[str] | None = None,
    ) -> SubfolderSuggestion | None:
        if requests is None:
            logger.info(
                "requests not installed (pip install '.[intelligence]'); "
                "skipping AI subfolder suggestion for %s",
                record.path,
            )
            return None

        try:
            response = requests.post(
                f"{self._host}/api/generate",
                json={
                    "model": self._model,
                    "prompt": self._build_prompt(record, category, existing_subfolders or []),
                    "stream": False,
                    "format": "json",
                },
                timeout=self._timeout,
            )
            response.raise_for_status()
            payload = json.loads(response.json()["response"])
        except Exception:
            logger.warning(
                "Ollama subfolder suggestion unavailable for %s", record.path, exc_info=True
            )
            return None

        subfolder = payload.get("subfolder")
        if not isinstance(subfolder, str):
            logger.info(
                "classifier response missing a usable 'subfolder' string for %s", record.path
            )
            return None

        return SubfolderSuggestion(
            subfolder=subfolder,
            confidence=float(payload.get("confidence", 0.5)),
            reason=payload.get("reason", f"suggested subfolder within '{category}'"),
        )

    def _build_prompt(
        self, record: AnalysisRecord, category: str, existing_subfolders: list[str]
    ) -> str:
        # best_available_text falls back to a vision-model description when
        # OCR found nothing (e.g. most UI screenshots) -- without this, a
        # vision-only image would be searchable but never get a
        # content-aware subfolder suggestion, only the plain category root.
        snippet = best_available_text(record)[:500]

        # Without this, two files about the same topic processed minutes
        # apart get two different, near-duplicate folder names (a live run
        # produced "Energy_Savings" and "Energysavings" for two energy-bill
        # PDFs) -- the model has no way to know a fitting folder already
        # exists unless it's told.
        if existing_subfolders:
            existing_note = (
                "Subfolders already used in this category: "
                + ", ".join(repr(s) for s in existing_subfolders)
                + ". If one of these already fits this file, reuse its EXACT spelling "
                "instead of inventing a new, similarly-named one."
            )
        else:
            existing_note = "No subfolders exist in this category yet."

        return (
            f"A file has already been sorted into the '{category}' category. Suggest an "
            "OPTIONAL, more specific relative subfolder within it to further organize the "
            "file (e.g. 'Work/Meetings', 'Taxes/2025'), using forward slashes only. If no "
            "more specific subfolder is warranted, respond with an empty string for "
            "'subfolder'. Your answer must be a short relative folder path only — never "
            "an absolute path, never '..', never a drive letter, never '~'.\n"
            f"{existing_note}\n"
            f"Filename: {record.path.name}\n"
            f"MIME type: {record.mime_type}\n"
            f"Text snippet: {snippet!r}\n"
            'Respond with JSON only: {"subfolder": "<relative subfolder or empty string>", '
            '"confidence": <0.0-1.0>, "reason": "<short reason>"}'
        )
