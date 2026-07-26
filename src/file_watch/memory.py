"""Cross-cutting memory / M4 correction store.

Same table serves both learning (recording when a user overrides an AI's
suggested subfolder) and the later persistent-memory / categories /
project-knowledge goal (Phase 10) — built once here, per the project plan.

Learning is keyed by (category, extension), never by absolute path (see
requirement in the hierarchical-classification redesign): once a user has
corrected one ambiguous file's subfolder within a category, later files of
that same extension in that same category are routed straight from this
history — no repeat AI classification or repeat prompt needed. Only a
relative subfolder is ever stored, never an absolute path.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from file_watch.interfaces import AnalysisRecord


class CorrectionStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def record_correction(self, record: AnalysisRecord, category: str, subfolder: str) -> None:
        """`subfolder` is relative to the category directory — "" means
        "no subfolder, just the category root". Never an absolute path."""
        self.conn.execute(
            "INSERT INTO corrections "
            "(created_at, path, suffix, mime_type, category, subfolder, features) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                datetime.now().isoformat(),
                str(record.path),
                record.metadata.get("suffix", ""),
                record.mime_type,
                category,
                subfolder,
                json.dumps(record.metadata),
            ),
        )
        self.conn.commit()

    def suggest_subfolder(self, category: str, record: AnalysisRecord) -> str | None:
        """The most common relative subfolder previously chosen for files
        of this extension within this category. `None` means no history
        exists yet; an empty string is a valid, meaningful result — "prior
        corrections say this extension needs no subfolder in this category"."""
        suffix = record.metadata.get("suffix", "")
        if not suffix:
            return None

        row = self.conn.execute(
            "SELECT subfolder, COUNT(*) AS n FROM corrections "
            "WHERE category = ? AND suffix = ? GROUP BY subfolder ORDER BY n DESC LIMIT 1",
            (category, suffix),
        ).fetchone()
        if row is None:
            return None
        return row["subfolder"]
