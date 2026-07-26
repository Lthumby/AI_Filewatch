"""M1 — a persistent work queue that decouples detection from processing.

Backed by SQLite (the `queue` table) rather than an in-memory structure so
that a burst of events survives a restart, per the M1 exit criteria.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from file_watch.interfaces import EventType, FileEvent


class WorkQueue:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def enqueue(self, event: FileEvent) -> int:
        cur = self.conn.execute(
            "INSERT INTO queue (path, event_type, detected_at, dequeued) "
            "VALUES (?, ?, ?, 0)",
            (str(event.path), event.event_type.value, event.detected_at.isoformat()),
        )
        self.conn.commit()
        return cur.lastrowid

    def dequeue(self) -> FileEvent | None:
        """Pop the oldest unprocessed event, or None if the queue is empty."""
        row = self.conn.execute(
            "SELECT * FROM queue WHERE dequeued = 0 ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        self.conn.execute("UPDATE queue SET dequeued = 1 WHERE id = ?", (row["id"],))
        self.conn.commit()
        return FileEvent(
            path=Path(row["path"]),
            event_type=EventType(row["event_type"]),
            detected_at=datetime.fromisoformat(row["detected_at"]),
        )

    def pending_count(self) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM queue WHERE dequeued = 0"
        ).fetchone()
        return row["n"]
