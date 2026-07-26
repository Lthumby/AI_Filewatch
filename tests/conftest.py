"""Scratch fixtures: a disposable directory tree rebuilt per test run."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from file_watch import db
from file_watch.executor import Executor

KNOWN_TREE = {
    "inbox/report.pdf": b"%PDF-1.4 fake pdf content",
    "inbox/photo.jpg": b"\xff\xd8\xff fake jpeg bytes",
    "inbox/notes.txt": "just some notes",
    "inbox/archive.zip": b"PK\x03\x04 fake zip bytes",
}


@pytest.fixture
def scratch_dir(tmp_path: Path) -> Path:
    for rel_path, content in KNOWN_TREE.items():
        full_path = tmp_path / rel_path
        full_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if isinstance(content, str) else "wb"
        with full_path.open(mode) as f:
            f.write(content)
    return tmp_path


@pytest.fixture
def db_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    yield conn
    conn.close()


@pytest.fixture
def executor(db_conn: sqlite3.Connection) -> Executor:
    return Executor(db_conn, dry_run=False)
