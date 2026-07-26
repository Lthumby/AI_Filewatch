"""M5 — makes the collection searchable by meaning.

Backed by hnswlib (an approximate-nearest-neighbor library used at real
production scale) rather than a brute-force scan, so search stays fast
well beyond personal-collection sizes. SQLite remains the durable source
of truth for the vectors themselves (the `embeddings` table in db.py) --
the HNSW index is a rebuildable performance layer on top, persisted to a
file next to the database and reconstructed from SQLite automatically if
that file is ever missing or fails to load.

(An earlier version targeted sqlite-vec, a SQLite extension for the same
job, which would have kept everything in one file. That's off the table
on this machine: the installed Python build has SQLite extension loading
disabled entirely -- `Connection.enable_load_extension` doesn't exist --
which is a property of the Python distribution, not something this
project can work around. hnswlib needs no such support.)
"""

from __future__ import annotations

import logging
import sqlite3
from array import array
from datetime import datetime
from pathlib import Path

import hnswlib

from file_watch.embeddings import OllamaEmbedder
from file_watch.interfaces import AnalysisRecord, best_available_text

logger = logging.getLogger(__name__)

INITIAL_CAPACITY = 1_000


def _pack(vector: list[float]) -> bytes:
    return array("f", vector).tobytes()


def _unpack(blob: bytes) -> list[float]:
    vector = array("f")
    vector.frombytes(blob)
    return list(vector)


class SearchIndex:
    def __init__(
        self,
        conn: sqlite3.Connection,
        embedder: OllamaEmbedder,
        index_path: Path | None = None,
    ) -> None:
        """`index_path`, if given, should be unique per embedding model
        (different models produce different-dimension/meaning vectors that
        can't share one HNSW index) -- e.g. `<db_path>.<model>.hnsw`. None
        keeps the index in memory only, for tests or short-lived runs."""
        self.conn = conn
        self._embedder = embedder
        self._index_path = index_path
        self._index: hnswlib.Index | None = None

    def index(self, record: AnalysisRecord, path: Path) -> None:
        """Embed and store `record`'s content under `path` (its current,
        possibly-just-moved location). A no-op, not an error, if the
        embedder is unavailable."""
        text = best_available_text(record)
        vector = self._embedder.embed(text)
        if vector is None:
            return

        hnsw_index = self._ensure_index(len(vector))

        existing = self.conn.execute(
            "SELECT id FROM embeddings WHERE path = ? AND model = ?",
            (str(path), self._embedder.model),
        ).fetchone()
        if existing is not None:
            self._mark_deleted(hnsw_index, existing["id"])
            self.conn.execute("DELETE FROM embeddings WHERE id = ?", (existing["id"],))

        cur = self.conn.execute(
            "INSERT INTO embeddings (path, created_at, model, vector) VALUES (?, ?, ?, ?)",
            (str(path), datetime.now().isoformat(), self._embedder.model, _pack(vector)),
        )
        self.conn.commit()

        self._grow_if_needed(hnsw_index, by=1)
        hnsw_index.add_items([vector], [cur.lastrowid])
        self._save_index()

    def search(self, query: str, top_k: int = 10) -> list[tuple[Path, float]]:
        """The `top_k` indexed files whose content is most similar to
        `query`, best match first. Empty list if the embedder is
        unavailable or nothing has been indexed with the current model yet."""
        query_vector = self._embedder.embed(query)
        if query_vector is None:
            return []

        # hnswlib's get_current_count() includes soft-deleted elements
        # (mark_deleted doesn't shrink it), so it's the wrong denominator
        # for `k` -- the SQLite row count is the source of truth for how
        # many *active* vectors actually exist to be found.
        active_count = self.conn.execute(
            "SELECT COUNT(*) AS n FROM embeddings WHERE model = ?", (self._embedder.model,)
        ).fetchone()["n"]
        if active_count == 0:
            return []

        hnsw_index = self._ensure_index(len(query_vector))
        k = min(top_k, active_count)
        try:
            labels, distances = hnsw_index.knn_query([query_vector], k=k)
        except RuntimeError:
            # HNSW graphs with many soft-deleted nodes relative to their
            # size can fail to route to enough live neighbors even when
            # k <= active_count in principle. Not enough live candidates
            # reachable is "no results", not a crash.
            logger.warning("HNSW query failed for k=%d; returning no results", k, exc_info=True)
            return []

        results = []
        for label, distance in zip(labels[0], distances[0]):
            row = self.conn.execute(
                "SELECT path FROM embeddings WHERE id = ?", (int(label),)
            ).fetchone()
            if row is None:
                continue  # a stale label whose row was since deleted
            results.append((Path(row["path"]), 1.0 - float(distance)))
        return results

    def remove(self, path: Path) -> None:
        row = self.conn.execute(
            "SELECT id FROM embeddings WHERE path = ? AND model = ?",
            (str(path), self._embedder.model),
        ).fetchone()
        if row is None:
            return
        if self._index is not None:
            self._mark_deleted(self._index, row["id"])
        self.conn.execute("DELETE FROM embeddings WHERE id = ?", (row["id"],))
        self.conn.commit()
        self._save_index()

    def prune_missing(self) -> int:
        """Remove index entries whose file no longer exists on disk.
        Nothing currently keeps the search index in sync when a file
        moves outside the normal watch pipeline (e.g. `file-watch
        maintain`'s dedup/archival moves, or a file that got reprocessed
        multiple times before route_file()'s reprocessing guard existed)
        -- those leave dead entries behind. Returns the number removed."""
        rows = self.conn.execute(
            "SELECT path FROM embeddings WHERE model = ?", (self._embedder.model,)
        ).fetchall()
        removed = 0
        for row in rows:
            path = Path(row["path"])
            if not path.exists():
                self.remove(path)
                removed += 1
        return removed

    def _ensure_index(self, dim: int) -> hnswlib.Index:
        if self._index is not None:
            return self._index

        index = hnswlib.Index(space="cosine", dim=dim)
        if self._index_path is not None and self._index_path.exists():
            try:
                index.load_index(str(self._index_path))
                self._index = index
                return index
            except Exception:
                logger.warning(
                    "failed to load HNSW index at %s; rebuilding from SQLite",
                    self._index_path,
                    exc_info=True,
                )

        rows = self.conn.execute(
            "SELECT id, vector FROM embeddings WHERE model = ?", (self._embedder.model,)
        ).fetchall()
        index.init_index(
            max_elements=max(INITIAL_CAPACITY, len(rows) * 2),
            ef_construction=200,
            M=16,
        )
        index.set_ef(50)
        if rows:
            index.add_items([_unpack(row["vector"]) for row in rows], [row["id"] for row in rows])
        self._index = index
        self._save_index()  # pay the rebuild cost once, not on every call
        return index

    @staticmethod
    def _grow_if_needed(index: hnswlib.Index, by: int) -> None:
        if index.get_current_count() + by > index.get_max_elements():
            index.resize_index(index.get_max_elements() * 2 + by)

    @staticmethod
    def _mark_deleted(index: hnswlib.Index, label: int) -> None:
        try:
            index.mark_deleted(label)
        except RuntimeError:
            pass  # already deleted, or was never added to this index instance

    def _save_index(self) -> None:
        if self._index_path is not None and self._index is not None:
            self._index_path.parent.mkdir(parents=True, exist_ok=True)
            self._index.save_index(str(self._index_path))
