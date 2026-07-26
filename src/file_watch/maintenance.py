"""M6 — duplicate detection, archival, and storage reporting.

"Refactor into the specialized agents" from the project plan is already
satisfied structurally: every role (Watcher, Analyzer, RuleEngine,
AIClassifier, Executor, MemoryStore) has been a swappable Protocol
implementation since M0 (see interfaces.py). A literal split into separate
OS processes would be over-engineering for a personal, single-machine
tool, so these stay in-process, decoupled modules — the interfaces are
already the "clean seam" the plan asked for.

What M6 actually adds is here: finding duplicates, finding stale files,
and a storage breakdown. Nothing in this module deletes or moves
anything itself — see cli.py's `maintain` command, which turns these
findings into ordinary Executor proposals, reviewable and reversible like
every other move in the system.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path


def _hash_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_duplicates(root: Path) -> dict[str, list[Path]]:
    """Groups of files under `root` with identical content (by sha256
    hash), keyed by hash. Only groups with 2+ members are included."""
    by_hash: dict[str, list[Path]] = defaultdict(list)
    for path in root.rglob("*"):
        if path.is_file():
            by_hash[_hash_file(path)].append(path)
    return {h: paths for h, paths in by_hash.items() if len(paths) > 1}


def find_stale_files(root: Path, older_than_days: int) -> list[Path]:
    """Files under `root` last modified more than `older_than_days` ago."""
    cutoff = datetime.now() - timedelta(days=older_than_days)
    return [
        path
        for path in root.rglob("*")
        if path.is_file() and datetime.fromtimestamp(path.stat().st_mtime) < cutoff
    ]


@dataclass(frozen=True, slots=True)
class StorageReport:
    total_bytes: int
    by_subdir: dict[str, int] = field(default_factory=dict)


def storage_report(root: Path) -> StorageReport:
    """Bytes used under `root`, broken down by top-level subdirectory
    (e.g. Documents/, Images/) — a simple stand-in for the plan's
    'storage optimization' goal."""
    by_subdir: dict[str, int] = defaultdict(int)
    total = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        size = path.stat().st_size
        total += size
        parts = path.relative_to(root).parts
        top = parts[0] if len(parts) > 1 else "(root)"
        by_subdir[top] += size
    return StorageReport(total_bytes=total, by_subdir=dict(by_subdir))
