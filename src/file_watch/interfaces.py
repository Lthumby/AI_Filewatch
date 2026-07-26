"""Shared data types and the six runtime-role interfaces.

Defining these as Protocols up front means the eventual "refactor into
independent agents" (M6) is an implementation swap, not a rewrite: every
component here already depends on an interface, not a concrete class.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


class EventType(str, Enum):
    CREATED = "created"
    MODIFIED = "modified"
    MOVED = "moved"


class JournalStatus(str, Enum):
    PENDING = "pending"
    COMMITTED = "committed"
    UNDONE = "undone"


class DecisionSource(str, Enum):
    RULE = "rule"
    CLASSIFIER = "classifier"
    LEARNED = "learned"  # matched a prior user correction, no LLM call needed
    USER = "user"


@dataclass(frozen=True, slots=True)
class FileEvent:
    """A raw filesystem event handed from the Watcher to the queue (M1)."""

    path: Path
    event_type: EventType
    detected_at: datetime = field(default_factory=datetime.now)


@dataclass(frozen=True, slots=True)
class AnalysisRecord:
    """Structured facts about a file, produced by the Analyzer (M2)."""

    path: Path
    mime_type: str
    size_bytes: int
    extracted_text: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def best_available_text(record: AnalysisRecord) -> str:
    """What we actually have to say about a file's content, in priority
    order: OCR/PDF/plain text, then a vision-model description (for
    images OCR found nothing in), falling back to just the filename so
    every file has *something*. Both the AI Classifier's subfolder
    suggestion (classifier.py) and the search index (search_index.py)
    use this same priority order — a vision-described screenshot should
    get the same content-aware treatment as an OCR'd one, not just be
    searchable while landing in a generic subfolder."""
    return record.extracted_text or record.metadata.get("vision_description") or record.path.name


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    """A proposed destination for a file.

    `category` is the top-level category (e.g. "Documents") this decision
    lives under — always Rule Engine-determined (see rules.py). The AI
    Classifier never produces one of these directly; it only suggests an
    optional subfolder *within* an already-decided category (see
    SubfolderSuggestion and pipeline.py). `dest_path` for a rule/learned
    decision is `category_dir/filename`; pipeline.py builds a temporary
    RoutingDecision with the candidate subfolder folded into `dest_path`
    only to reuse the same confirm() UI, never to let the model pick the
    category.
    """

    src_path: Path
    dest_path: Path
    reason: str
    source: DecisionSource
    category: str
    confidence: float = 1.0


@dataclass(frozen=True, slots=True)
class SubfolderSuggestion:
    """The AI Classifier's raw answer: an optional relative subfolder
    *within* a category the Rule Engine already chose. `subfolder` is
    untrusted, unvalidated model output — the caller (pipeline.py) must
    always run it through `path_safety.validate_relative_subfolder()`
    before using it for anything. Never an absolute path, never the
    category itself."""

    subfolder: str
    confidence: float
    reason: str


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """A row in the undo journal — the record M0 exists to guarantee."""

    id: int
    created_at: datetime
    src_path: Path
    dest_path: Path
    reason: str
    status: JournalStatus


@runtime_checkable
class Watcher(Protocol):
    """M1 — detects new/changed files in watched folders."""

    def start(self) -> None: ...
    def stop(self) -> None: ...


@runtime_checkable
class Analyzer(Protocol):
    """M2 — turns a raw file into a structured analysis record."""

    def analyze(self, path: Path) -> AnalysisRecord: ...


@runtime_checkable
class RuleEngine(Protocol):
    """M3 — proposes destinations for unambiguous files."""

    def evaluate(self, record: AnalysisRecord) -> RoutingDecision | None: ...


@runtime_checkable
class AIClassifier(Protocol):
    """M4 — suggests an optional subfolder *within* a category the Rule
    Engine already chose. Never chooses the category itself.

    `existing_subfolders` (already-used subfolder names in this category)
    lets the model reuse a fitting existing name instead of inventing a
    new, near-duplicate one for the same topic — without it, "Energy
    Bills" and "Energy_Bills" can both end up existing side by side.

    Returns None when it has no confident suggestion (model unreachable,
    malformed response, etc.) — that's a normal outcome, not an error.
    """

    def classify(
        self, record: AnalysisRecord, category: str, existing_subfolders: list[str] | None = None
    ) -> SubfolderSuggestion | None: ...


@runtime_checkable
class Executor(Protocol):
    """M0 — the only component allowed to touch the filesystem."""

    def propose(self, src: Path, dest: Path, reason: str) -> JournalEntry: ...
    def commit(self, entry_id: int) -> None: ...
    def undo(self, entry_id: int) -> None: ...


@runtime_checkable
class MemoryStore(Protocol):
    """Cross-cutting — audit log plus the M4 correction/memory substrate.

    Learning is keyed by (category, extension), never by absolute path —
    a correction made once for "invoice.pdf files in Documents" should
    apply to every future PDF the Rule Engine puts in Documents, not just
    that one file's exact path.
    """

    def record_correction(self, record: AnalysisRecord, category: str, subfolder: str) -> None: ...
