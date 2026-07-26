"""Structured logging setup.

The SQLite journal (db.py) is the queryable audit trail; this just makes
sure everything also lands in a human-readable log file and on stdout.
Rotates so a long-running service (the whole point of the launchd
install) doesn't grow an unbounded log file forever.
"""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"

DEFAULT_MAX_BYTES = 10 * 1024 * 1024  # 10 MB per file
DEFAULT_BACKUP_COUNT = 5  # plus the active file: 60 MB retained, worst case


def setup_logging(
    log_path: Path,
    level: int = logging.INFO,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=level,
        format=FORMAT,
        handlers=[
            logging.handlers.RotatingFileHandler(
                log_path, maxBytes=max_bytes, backupCount=backup_count
            ),
            logging.StreamHandler(),
        ],
        # basicConfig() is a silent no-op if the root logger already has
        # handlers (e.g. a prior call in the same process, or a library
        # dependency configuring logging first) -- force=True makes this
        # function actually take effect every time it's called, rather
        # than sometimes doing nothing.
        force=True,
    )
