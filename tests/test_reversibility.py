"""Reversibility invariant: applying the undo journal restores the
original tree exactly, no matter how many moves were committed in between.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from file_watch.executor import Executor


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_undo_all_restores_the_original_tree(scratch_dir: Path, executor: Executor) -> None:
    before = _snapshot(scratch_dir)

    moves = [
        (scratch_dir / "inbox/report.pdf", scratch_dir / "documents/report.pdf"),
        (scratch_dir / "inbox/photo.jpg", scratch_dir / "media/photo.jpg"),
        (scratch_dir / "inbox/archive.zip", scratch_dir / "archives/archive.zip"),
    ]
    for src, dest in moves:
        entry = executor.propose(src, dest, reason="test move")
        executor.commit(entry.id)

    assert _snapshot(scratch_dir) != before  # sanity check: moves actually happened

    executor.undo_all()

    assert _snapshot(scratch_dir) == before
