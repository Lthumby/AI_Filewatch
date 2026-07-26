"""M0 — the sole writer to disk.

Nothing moves a file until the move is journaled and reversible. Every
operation is a two-step commit: `propose()` always writes the intended move
to the append-only journal first; `commit()` is the only thing that ever
touches the filesystem. Dry-run falls out for free — in dry-run mode
`commit()` previews instead of performing the rename, so the journal entry
stays `pending` and can be committed for real later (approval mode).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from file_watch.interfaces import JournalEntry, JournalStatus

logger = logging.getLogger(__name__)


class UnknownJournalEntryError(ValueError):
    pass


class InvalidTransitionError(ValueError):
    pass


class Executor:
    def __init__(self, conn: sqlite3.Connection, dry_run: bool = True) -> None:
        self.conn = conn
        self.dry_run = dry_run

    def propose(self, src: Path, dest: Path, reason: str) -> JournalEntry:
        """Journal an intended move. Does not touch the filesystem.

        Idempotent for repeat proposals: if a duplicate watcher event (or
        any other caller) proposes the same src -> dest while an earlier
        proposal is still pending, the existing entry is reused instead of
        inserting a duplicate row. Committed entries are never deduped this
        way — a later, genuinely new move into the same src/dest pair still
        gets its own entry.
        """
        pending = self._find_pending(src, dest)
        if pending is not None:
            logger.info("propose: reusing pending entry %s for %s -> %s", pending.id, src, dest)
            return pending

        now = datetime.now()
        cur = self.conn.execute(
            "INSERT INTO journal (created_at, src_path, dest_path, reason, status) "
            "VALUES (?, ?, ?, ?, ?)",
            (now.isoformat(), str(src), str(dest), reason, JournalStatus.PENDING.value),
        )
        self.conn.commit()
        entry = JournalEntry(
            id=cur.lastrowid,
            created_at=now,
            src_path=src,
            dest_path=dest,
            reason=reason,
            status=JournalStatus.PENDING,
        )
        logger.info("proposed: %s -> %s (%s)", src, dest, reason)
        return entry

    def commit(self, entry_id: int) -> None:
        """Perform a proposed move. In dry-run mode, preview only."""
        entry = self.get_entry(entry_id)
        if entry.status is not JournalStatus.PENDING:
            raise InvalidTransitionError(
                f"journal entry {entry_id} is {entry.status.value}, not pending"
            )

        if self.dry_run:
            logger.info("[dry-run] would move: %s -> %s", entry.src_path, entry.dest_path)
            return

        dest_path = entry.dest_path
        if entry.src_path.resolve() != dest_path.resolve():
            resolved = self._resolve_collision(dest_path)
            if resolved != dest_path:
                logger.warning(
                    "destination %s already exists; using %s instead", dest_path, resolved
                )
                self._update_dest_path(entry_id, resolved)
                dest_path = resolved
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            entry.src_path.rename(dest_path)

        self._set_status(entry_id, JournalStatus.COMMITTED)
        logger.info("committed: %s -> %s", entry.src_path, dest_path)

    def undo(self, entry_id: int) -> None:
        """Reverse a committed move."""
        entry = self.get_entry(entry_id)
        if entry.status is not JournalStatus.COMMITTED:
            raise InvalidTransitionError(
                f"journal entry {entry_id} is {entry.status.value}, not committed"
            )

        if entry.src_path.resolve() != entry.dest_path.resolve():
            entry.src_path.parent.mkdir(parents=True, exist_ok=True)
            entry.dest_path.rename(entry.src_path)

        self._set_status(entry_id, JournalStatus.UNDONE)
        logger.info("undone: %s -> %s", entry.dest_path, entry.src_path)

    def undo_all(self) -> None:
        """Reverse every committed entry, most recent first."""
        rows = self.conn.execute(
            "SELECT id FROM journal WHERE status = ? ORDER BY id DESC",
            (JournalStatus.COMMITTED.value,),
        ).fetchall()
        for row in rows:
            self.undo(row["id"])

    def get_entry(self, entry_id: int) -> JournalEntry:
        row = self.conn.execute(
            "SELECT * FROM journal WHERE id = ?", (entry_id,)
        ).fetchone()
        if row is None:
            raise UnknownJournalEntryError(f"no journal entry with id {entry_id}")
        return self._row_to_entry(row)

    def _find_pending(self, src: Path, dest: Path) -> JournalEntry | None:
        row = self.conn.execute(
            "SELECT * FROM journal WHERE src_path = ? AND dest_path = ? AND status = ? "
            "ORDER BY id DESC LIMIT 1",
            (str(src), str(dest), JournalStatus.PENDING.value),
        ).fetchone()
        return self._row_to_entry(row) if row is not None else None

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> JournalEntry:
        return JournalEntry(
            id=row["id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            src_path=Path(row["src_path"]),
            dest_path=Path(row["dest_path"]),
            reason=row["reason"],
            status=JournalStatus(row["status"]),
        )

    def _set_status(self, entry_id: int, status: JournalStatus) -> None:
        self.conn.execute(
            "UPDATE journal SET status = ? WHERE id = ?", (status.value, entry_id)
        )
        self.conn.commit()

    def _update_dest_path(self, entry_id: int, dest_path: Path) -> None:
        self.conn.execute(
            "UPDATE journal SET dest_path = ? WHERE id = ?", (str(dest_path), entry_id)
        )
        self.conn.commit()

    @staticmethod
    def _resolve_collision(dest: Path) -> Path:
        """Never silently overwrite an existing file. `foo.pdf` becomes
        `foo (1).pdf`, `foo (2).pdf`, etc. until a free name is found."""
        if not dest.exists():
            return dest
        parent, stem, suffix = dest.parent, dest.stem, dest.suffix
        n = 1
        while True:
            candidate = parent / f"{stem} ({n}){suffix}"
            if not candidate.exists():
                return candidate
            n += 1
