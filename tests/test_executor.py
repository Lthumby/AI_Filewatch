from __future__ import annotations

from pathlib import Path

import pytest

from file_watch.executor import Executor, InvalidTransitionError
from file_watch.interfaces import JournalStatus


def test_propose_journals_without_moving(scratch_dir: Path, executor: Executor) -> None:
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"

    entry = executor.propose(src, dest, reason="test")

    assert entry.status is JournalStatus.PENDING
    assert src.exists()
    assert not dest.exists()


def test_commit_performs_the_move(scratch_dir: Path, executor: Executor) -> None:
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"
    entry = executor.propose(src, dest, reason="test")

    executor.commit(entry.id)

    assert not src.exists()
    assert dest.exists()
    assert executor.get_entry(entry.id).status is JournalStatus.COMMITTED


def test_dry_run_previews_without_moving(scratch_dir: Path, db_conn) -> None:
    dry_executor = Executor(db_conn, dry_run=True)
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"
    entry = dry_executor.propose(src, dest, reason="test")

    dry_executor.commit(entry.id)

    assert src.exists()
    assert not dest.exists()
    assert dry_executor.get_entry(entry.id).status is JournalStatus.PENDING


def test_undo_reverses_a_committed_move(scratch_dir: Path, executor: Executor) -> None:
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"
    entry = executor.propose(src, dest, reason="test")
    executor.commit(entry.id)

    executor.undo(entry.id)

    assert src.exists()
    assert not dest.exists()
    assert executor.get_entry(entry.id).status is JournalStatus.UNDONE


def test_cannot_undo_a_pending_entry(scratch_dir: Path, executor: Executor) -> None:
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"
    entry = executor.propose(src, dest, reason="test")

    with pytest.raises(InvalidTransitionError):
        executor.undo(entry.id)


def test_cannot_commit_twice(scratch_dir: Path, executor: Executor) -> None:
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"
    entry = executor.propose(src, dest, reason="test")
    executor.commit(entry.id)

    with pytest.raises(InvalidTransitionError):
        executor.commit(entry.id)


def test_duplicate_pending_proposal_is_idempotent(scratch_dir: Path, db_conn) -> None:
    dry_executor = Executor(db_conn, dry_run=True)
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"

    first = dry_executor.propose(src, dest, reason="watcher event 1")
    second = dry_executor.propose(src, dest, reason="watcher event 2 (duplicate)")

    assert first.id == second.id
    row_count = db_conn.execute("SELECT COUNT(*) AS n FROM journal").fetchone()["n"]
    assert row_count == 1


def test_committed_entry_does_not_block_a_new_proposal(
    scratch_dir: Path, executor: Executor
) -> None:
    src = scratch_dir / "inbox/notes.txt"
    dest = scratch_dir / "sorted/notes.txt"
    first = executor.propose(src, dest, reason="first move")
    executor.commit(first.id)

    # A new file later lands at the same src path; the same src/dest pair
    # must get its own entry, not be silently merged with the committed one.
    src.write_text("a new file, same original path")
    second = executor.propose(src, dest, reason="second move, same pair")

    assert second.id != first.id


def test_commit_never_overwrites_an_existing_file_at_dest(
    scratch_dir: Path, executor: Executor
) -> None:
    existing = scratch_dir / "sorted/notes.txt"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("original content, must survive")

    src = scratch_dir / "inbox/notes.txt"
    entry = executor.propose(src, existing, reason="would collide")

    executor.commit(entry.id)

    # The original file at dest was never touched.
    assert existing.read_text() == "original content, must survive"
    # The incoming file landed at an auto-suffixed path instead.
    collided_path = scratch_dir / "sorted/notes (1).txt"
    assert collided_path.exists()
    assert collided_path.read_text() == "just some notes"
    assert not src.exists()

    # The journal reflects what actually happened, so undo reverses correctly.
    committed = executor.get_entry(entry.id)
    assert committed.dest_path == collided_path

    executor.undo(entry.id)
    assert src.exists()
    assert not collided_path.exists()
    assert existing.read_text() == "original content, must survive"
