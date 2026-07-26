"""SQLite schema and connection helper.

One database backs three concerns on purpose (see README "Architectural
decisions"): the undo journal (M0), the work queue (M1), and — starting at
M4 — the correction/memory store. Querying action history was always going
to be needed, so a flat append-only log was never the better default.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    src_path TEXT NOT NULL,
    dest_path TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    dequeued INTEGER NOT NULL DEFAULT 0
);

-- Learning is keyed by (category, suffix), never by absolute path: a
-- correction made once for PDFs in Documents should apply to every future
-- PDF the Rule Engine puts in Documents, not just that one file's exact
-- path. `subfolder` is a relative-to-category folder ("" means "no
-- subfolder, just the category root") -- never an absolute path.
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    path TEXT NOT NULL,
    suffix TEXT NOT NULL,
    mime_type TEXT,
    category TEXT NOT NULL,
    subfolder TEXT NOT NULL,
    features TEXT
);

CREATE INDEX IF NOT EXISTS idx_corrections_category_suffix ON corrections (category, suffix);

-- M5: semantic search. `id` (not `path`) is the primary key because it
-- doubles as the integer label the HNSW index (search_index.py) uses --
-- SQLite is the durable source of truth for the vectors themselves; the
-- HNSW index is a rebuildable performance layer on top, reconstructed
-- from these rows if its on-disk file is ever missing or stale. `model`
-- is recorded per-row so switching embedding models doesn't silently mix
-- incompatible vector spaces -- search just filters to the current model.
CREATE TABLE IF NOT EXISTS embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    model TEXT NOT NULL,
    vector BLOB NOT NULL,
    UNIQUE(path, model)
);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: the Watcher delivers events from its own
    # thread (watchdog's Observer) but shares this connection with the
    # main loop. SQLite still serializes writes internally.
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
