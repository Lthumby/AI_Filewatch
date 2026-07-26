from __future__ import annotations

import os
import time
from pathlib import Path

from file_watch.maintenance import find_duplicates, find_stale_files, storage_report


def test_find_duplicates_groups_identical_content(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("same content")
    (tmp_path / "b.txt").write_text("same content")
    (tmp_path / "c.txt").write_text("different content")

    groups = find_duplicates(tmp_path)

    assert len(groups) == 1
    (paths,) = groups.values()
    assert {p.name for p in paths} == {"a.txt", "b.txt"}


def test_find_duplicates_ignores_unique_files(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one")
    (tmp_path / "b.txt").write_text("two")

    assert find_duplicates(tmp_path) == {}


def test_find_stale_files_respects_cutoff(tmp_path: Path) -> None:
    fresh = tmp_path / "fresh.txt"
    stale = tmp_path / "stale.txt"
    fresh.write_text("new")
    stale.write_text("old")

    old_time = time.time() - (100 * 86400)
    os.utime(stale, (old_time, old_time))

    result = find_stale_files(tmp_path, older_than_days=30)

    assert result == [stale]


def test_storage_report_breaks_down_by_top_level_subdir(tmp_path: Path) -> None:
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Images").mkdir()
    (tmp_path / "Documents" / "a.txt").write_bytes(b"x" * 100)
    (tmp_path / "Images" / "b.jpg").write_bytes(b"y" * 300)

    report = storage_report(tmp_path)

    assert report.total_bytes == 400
    assert report.by_subdir == {"Documents": 100, "Images": 300}
