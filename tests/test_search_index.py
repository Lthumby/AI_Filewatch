from __future__ import annotations

from pathlib import Path

import pytest

from file_watch.interfaces import AnalysisRecord, best_available_text
from file_watch.search_index import SearchIndex

VOCAB = ["invoice", "photo", "recipe"]


class FakeEmbedder:
    """A tiny bag-of-words stand-in for a real embedding model: cosine
    similarity between two of these vectors tracks shared-keyword overlap,
    which is exactly the property real semantic search tests need without
    depending on an actual local model."""

    def __init__(self, model: str = "fake-test-model") -> None:
        self.model = model

    def embed(self, text: str):
        lowered = text.lower()
        return [1.0 if word in lowered else 0.0 for word in VOCAB]


class NoneEmbedder:
    model = "unreachable"

    def embed(self, text: str):
        return None


def _record(path: Path, text: str) -> AnalysisRecord:
    return AnalysisRecord(
        path=path,
        mime_type="text/plain",
        size_bytes=0,
        extracted_text=text,
        metadata={"suffix": path.suffix.lstrip(".")},
    )


def test_best_available_text_prefers_extracted_text_then_vision_then_filename() -> None:
    with_text = AnalysisRecord(
        path=Path("/a.txt"), mime_type="text/plain", size_bytes=0, extracted_text="real content"
    )
    assert best_available_text(with_text) == "real content"

    vision_only = AnalysisRecord(
        path=Path("/photo.jpg"),
        mime_type="image/jpeg",
        size_bytes=0,
        metadata={"vision_description": "a sunset over the ocean"},
    )
    assert best_available_text(vision_only) == "a sunset over the ocean"

    neither = AnalysisRecord(path=Path("/mystery.bin"), mime_type="application/octet-stream", size_bytes=0)
    assert best_available_text(neither) == "mystery.bin"


def test_search_ranks_the_matching_document_first(db_conn) -> None:
    index = SearchIndex(db_conn, FakeEmbedder())
    index.index(_record(Path("/a/invoice.txt"), "invoice for services rendered"), Path("/a/invoice.txt"))
    index.index(_record(Path("/a/photo.txt"), "photo from vacation"), Path("/a/photo.txt"))

    results = index.search("invoice")

    assert results[0][0] == Path("/a/invoice.txt")
    assert results[0][1] > results[1][1]


def test_search_returns_empty_when_embedder_unavailable(db_conn) -> None:
    index = SearchIndex(db_conn, NoneEmbedder())

    assert index.search("anything") == []


def test_reindexing_same_path_updates_instead_of_duplicating(db_conn) -> None:
    index = SearchIndex(db_conn, FakeEmbedder())
    path = Path("/a/notes.txt")
    index.index(_record(path, "invoice content"), path)
    index.index(_record(path, "recipe content"), path)

    row_count = db_conn.execute("SELECT COUNT(*) AS n FROM embeddings").fetchone()["n"]
    assert row_count == 1

    results = index.search("recipe")
    assert results[0][0] == path
    assert results[0][1] == pytest.approx(1.0, abs=1e-4)


def test_search_is_scoped_to_the_current_embedding_model(db_conn) -> None:
    index_a = SearchIndex(db_conn, FakeEmbedder(model="model-a"))
    index_a.index(_record(Path("/a.txt"), "invoice content"), Path("/a.txt"))

    index_b = SearchIndex(db_conn, FakeEmbedder(model="model-b"))
    assert index_b.search("invoice") == []


def test_remove_drops_a_file_from_the_index(db_conn) -> None:
    index = SearchIndex(db_conn, FakeEmbedder())
    path = Path("/a/invoice.txt")
    index.index(_record(path, "invoice content"), path)
    assert index.search("invoice") != []

    index.remove(path)

    assert index.search("invoice") == []


def test_index_persists_to_disk_and_reloads(tmp_path: Path, db_conn) -> None:
    index_path = tmp_path / "search.hnsw"
    path = Path("/a/invoice.txt")

    first = SearchIndex(db_conn, FakeEmbedder(), index_path=index_path)
    first.index(_record(path, "invoice content"), path)
    assert index_path.exists()

    # A fresh instance (as a new process would create) must find the same
    # data without needing to re-embed it -- it loads the saved HNSW file.
    second = SearchIndex(db_conn, FakeEmbedder(), index_path=index_path)
    results = second.search("invoice")

    assert results and results[0][0] == path


def test_index_rebuilds_from_sqlite_if_index_file_is_missing(tmp_path: Path, db_conn) -> None:
    index_path = tmp_path / "search.hnsw"
    path = Path("/a/invoice.txt")

    first = SearchIndex(db_conn, FakeEmbedder(), index_path=index_path)
    first.index(_record(path, "invoice content"), path)
    index_path.unlink()  # simulate a lost/corrupted index file

    # SQLite still has the vector; a new instance must rebuild from it
    # rather than come up empty.
    second = SearchIndex(db_conn, FakeEmbedder(), index_path=index_path)
    results = second.search("invoice")

    assert results and results[0][0] == path
    assert index_path.exists()  # rebuilt copy gets saved back out


def test_prune_missing_removes_entries_for_deleted_files(tmp_path: Path, db_conn) -> None:
    """Nothing keeps the search index in sync when a file moves or is
    deleted outside the normal watch pipeline (e.g. `file-watch maintain`
    dedup/archival, or a file that got reprocessed multiple times before
    the reprocessing guard existed) -- prune_missing is how those dead
    entries get cleaned up."""
    index = SearchIndex(db_conn, FakeEmbedder())
    kept = tmp_path / "kept.txt"
    kept.write_text("invoice content")
    gone = tmp_path / "gone.txt"
    gone.write_text("invoice content")

    index.index(_record(kept, "invoice content"), kept)
    index.index(_record(gone, "invoice content"), gone)
    gone.unlink()  # simulate an external move/delete the index doesn't know about

    removed = index.prune_missing()

    assert removed == 1
    row_count = db_conn.execute("SELECT COUNT(*) AS n FROM embeddings").fetchone()["n"]
    assert row_count == 1
    results = index.search("invoice")
    assert [path for path, _ in results] == [kept]


def test_prune_missing_is_a_noop_when_nothing_is_stale(tmp_path: Path, db_conn) -> None:
    index = SearchIndex(db_conn, FakeEmbedder())
    path = tmp_path / "invoice.txt"
    path.write_text("invoice content")
    index.index(_record(path, "invoice content"), path)

    assert index.prune_missing() == 0
