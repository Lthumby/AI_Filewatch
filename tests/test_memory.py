from __future__ import annotations

from pathlib import Path

from file_watch.interfaces import AnalysisRecord
from file_watch.memory import CorrectionStore


def _record(path: Path) -> AnalysisRecord:
    return AnalysisRecord(
        path=path,
        mime_type="application/octet-stream",
        size_bytes=0,
        metadata={"suffix": path.suffix.lower().lstrip(".")},
    )


def test_suggest_subfolder_returns_none_with_no_history(db_conn) -> None:
    store = CorrectionStore(db_conn)

    assert store.suggest_subfolder("Documents", _record(Path("/inbox/notes.log"))) is None


def test_suggest_subfolder_returns_the_corrected_subfolder(db_conn) -> None:
    store = CorrectionStore(db_conn)
    record = _record(Path("/inbox/notes.log"))

    store.record_correction(record, category="Documents", subfolder="Logs/2026")

    result = store.suggest_subfolder("Documents", _record(Path("/inbox/other.log")))
    assert result == "Logs/2026"


def test_suggest_subfolder_distinguishes_no_history_from_learned_empty_subfolder(db_conn) -> None:
    store = CorrectionStore(db_conn)
    record = _record(Path("/inbox/notes.log"))

    assert store.suggest_subfolder("Documents", record) is None  # no history yet

    store.record_correction(record, category="Documents", subfolder="")  # learned: no subfolder

    assert store.suggest_subfolder("Documents", record) == ""  # meaningfully different from None


def test_suggest_subfolder_is_majority_vote_scoped_by_category_and_suffix(db_conn) -> None:
    store = CorrectionStore(db_conn)
    log_record = _record(Path("/inbox/a.log"))
    csv_record = _record(Path("/inbox/a.csv"))

    store.record_correction(log_record, "Documents", "Logs")
    store.record_correction(log_record, "Documents", "Logs")
    store.record_correction(log_record, "Documents", "Archive/Old")
    store.record_correction(csv_record, "Spreadsheets", "Finance")
    # Same extension, different category -- must not bleed into "Documents" results.
    store.record_correction(log_record, "Archives", "Compressed")

    assert store.suggest_subfolder("Documents", _record(Path("/inbox/new.log"))) == "Logs"
    assert store.suggest_subfolder("Spreadsheets", _record(Path("/inbox/new.csv"))) == "Finance"
    assert store.suggest_subfolder("Archives", _record(Path("/inbox/new.log"))) == "Compressed"


def test_record_correction_never_stores_an_absolute_path(db_conn) -> None:
    store = CorrectionStore(db_conn)
    record = _record(Path("/inbox/notes.log"))

    store.record_correction(record, category="Documents", subfolder="Work/Meetings")

    row = db_conn.execute("SELECT subfolder, category FROM corrections").fetchone()
    assert row["subfolder"] == "Work/Meetings"
    assert not row["subfolder"].startswith("/")
    assert row["category"] == "Documents"
