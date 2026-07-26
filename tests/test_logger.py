from __future__ import annotations

import logging
from pathlib import Path

from file_watch.logger import setup_logging


def _reset_root_logger() -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        handler.close()
        root.removeHandler(handler)


def test_log_file_rotates_instead_of_growing_unbounded(tmp_path: Path) -> None:
    """A long-running service (the whole point of installing this as a
    launchd service) must not grow one log file forever."""
    log_path = tmp_path / "file_watch.log"
    _reset_root_logger()
    try:
        setup_logging(log_path, max_bytes=1_000, backup_count=2)
        logger = logging.getLogger("test_rotation")

        for i in range(500):
            logger.info("padding line %d: %s", i, "x" * 50)

        rotated_files = list(tmp_path.glob("file_watch.log*"))
        assert log_path.exists()
        assert log_path.stat().st_size <= 1_000 + 500  # a little slack for the final write
        # backup_count=2 means at most the active file + 2 rotated copies.
        assert len(rotated_files) <= 3
        assert len(rotated_files) > 1  # actually rotated at least once given the volume
    finally:
        _reset_root_logger()


def test_setup_logging_creates_parent_directory(tmp_path: Path) -> None:
    log_path = tmp_path / "nested" / "dir" / "file_watch.log"
    try:
        setup_logging(log_path)
        assert log_path.parent.is_dir()
    finally:
        _reset_root_logger()
