from __future__ import annotations

import json
import urllib.request
from pathlib import Path

from file_watch.dashboard import (
    _organize_relative_parts,
    dashboard_data,
    parse_log_confidence,
    recent_actions,
    run_dashboard,
    summary_stats,
)
from file_watch.executor import Executor


def test_organize_relative_parts_splits_category_and_subfolder() -> None:
    root = Path("/organized")
    assert _organize_relative_parts(root / "Documents" / "notes.pdf", root) == ("Documents", "")
    assert _organize_relative_parts(
        root / "Documents" / "Work" / "Meetings" / "notes.pdf", root
    ) == ("Documents", "Work/Meetings")


def test_organize_relative_parts_returns_none_outside_organize_root() -> None:
    assert _organize_relative_parts(Path("/elsewhere/notes.pdf"), Path("/organized")) is None


def test_organize_relative_parts_returns_none_for_a_bare_file_in_the_root() -> None:
    assert _organize_relative_parts(Path("/organized/notes.pdf"), Path("/organized")) is None


def test_parse_log_confidence_extracts_auto_accepted(tmp_path: Path) -> None:
    log_path = tmp_path / "file_watch.log"
    log_path.write_text(
        "2026-07-26 10:14:36,160 INFO     file_watch.pipeline: auto-accept: applying AI "
        "subfolder suggestion for /Users/x/Downloads/Organized/Images/Work/Emails/note.png "
        "-> /Users/x/Downloads/Organized/Images/Work/Emails (confidence=0.80 >= threshold=0.75)\n"
    )

    events = parse_log_confidence(log_path)

    assert events["note.png"] == {"confidence": 0.80, "outcome": "accepted"}


def test_parse_log_confidence_extracts_declined(tmp_path: Path) -> None:
    log_path = tmp_path / "file_watch.log"
    log_path.write_text(
        "2026-07-26 10:14:51,120 INFO     file_watch.pipeline: auto-accept: declining "
        "low-confidence AI subfolder suggestion for /Users/x/Downloads/note.png "
        "(confidence=0.70 < threshold=0.75)\n"
    )

    events = parse_log_confidence(log_path)

    assert events["note.png"] == {"confidence": 0.70, "outcome": "declined"}


def test_parse_log_confidence_keeps_the_most_recent_mention(tmp_path: Path) -> None:
    log_path = tmp_path / "file_watch.log"
    log_path.write_text(
        "2026-07-26 10:00:00,000 INFO     file_watch.pipeline: auto-accept: declining "
        "low-confidence AI subfolder suggestion for /a/note.png (confidence=0.60 < threshold=0.75)\n"
        "2026-07-26 10:05:00,000 INFO     file_watch.pipeline: auto-accept: applying AI "
        "subfolder suggestion for /a/note.png -> /a/Sub (confidence=0.90 >= threshold=0.75)\n"
    )

    events = parse_log_confidence(log_path)

    assert events["note.png"] == {"confidence": 0.90, "outcome": "accepted"}


def test_parse_log_confidence_ignores_traceback_lines(tmp_path: Path) -> None:
    log_path = tmp_path / "file_watch.log"
    log_path.write_text(
        "  File \"foo.py\", line 1, in <module>\n"
        "    confidence=0.99 >= threshold=0.1)  # not a real log line\n"
    )

    assert parse_log_confidence(log_path) == {}


def test_parse_log_confidence_returns_empty_for_missing_file(tmp_path: Path) -> None:
    assert parse_log_confidence(tmp_path / "does_not_exist.log") == {}


def test_recent_actions_joins_journal_with_confidence(tmp_path: Path, db_conn) -> None:
    organize_root = tmp_path / "organized"
    executor = Executor(db_conn, dry_run=False)
    src = tmp_path / "inbox" / "note.png"
    src.parent.mkdir(parents=True)
    src.write_text("data")
    dest = organize_root / "Images" / "Work" / "Emails" / "note.png"
    entry = executor.propose(src, dest, "'.png' matched rule 'images'")
    executor.commit(entry.id)

    log_path = tmp_path / "file_watch.log"
    log_path.write_text(
        "2026-07-26 10:14:36,160 INFO     file_watch.pipeline: auto-accept: applying AI "
        f"subfolder suggestion for {src} -> {dest.parent} (confidence=0.80 >= threshold=0.75)\n"
    )

    actions = recent_actions(db_conn, organize_root, log_path)

    assert len(actions) == 1
    action = actions[0]
    assert action["filename"] == "note.png"
    assert action["category"] == "Images"
    assert action["subfolder"] == "Work/Emails"
    assert action["status"] == "committed"
    assert action["confidence"] == 0.80


def test_summary_stats_counts_by_status(tmp_path: Path, db_conn) -> None:
    executor = Executor(db_conn, dry_run=False)
    inbox = tmp_path / "inbox"
    inbox.mkdir()

    for name in ("a.txt", "b.txt"):
        src = inbox / name
        src.write_text("x")
        entry = executor.propose(src, tmp_path / "organized" / name, "rule")
        executor.commit(entry.id)

    stats = summary_stats(db_conn)

    assert stats["total_committed"] == 2
    assert stats["total_undone"] == 0
    assert stats["total_pending"] == 0
    assert stats["last_activity"] is not None


def test_dashboard_data_handles_a_missing_organize_root(tmp_path: Path, db_conn) -> None:
    data = dashboard_data(db_conn, tmp_path / "does_not_exist_yet", tmp_path / "no.log")

    assert data["storage"] is None
    assert data["actions"] == []
    assert data["summary"]["total_committed"] == 0


def test_dashboard_server_serves_html_and_json(tmp_path: Path) -> None:
    import sqlite3
    import threading
    import time

    from file_watch import db as db_module

    db_path = tmp_path / "fw.db"
    conn = db_module.connect(db_path)
    db_module.init_db(conn)
    conn.close()

    server_thread_started = threading.Event()

    def _serve():
        server_thread_started.set()
        run_dashboard(
            db_path, tmp_path / "organized", tmp_path / "file_watch.log",
            port=18420, open_browser=False,
        )

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    server_thread_started.wait(timeout=2)
    time.sleep(0.3)  # give the socket a moment to actually bind

    html_resp = urllib.request.urlopen("http://127.0.0.1:18420/", timeout=5)
    assert html_resp.status == 200
    assert b"file-watch" in html_resp.read()

    json_resp = urllib.request.urlopen("http://127.0.0.1:18420/api/data", timeout=5)
    assert json_resp.status == 200
    payload = json.loads(json_resp.read())
    assert "summary" in payload and "actions" in payload
