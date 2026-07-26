from __future__ import annotations

from pathlib import Path

import pytest

from file_watch.executor import Executor
from file_watch.interfaces import AnalysisRecord, DecisionSource, RoutingDecision, SubfolderSuggestion
from file_watch.memory import CorrectionStore
from file_watch.pipeline import make_auto_accept_confirm, noninteractive_confirm, route_file
from file_watch.rules import RuleEngine


def _record(path: Path, suffix: str | None = None) -> AnalysisRecord:
    return AnalysisRecord(
        path=path,
        mime_type="application/octet-stream",
        size_bytes=0,
        metadata={"suffix": suffix if suffix is not None else path.suffix.lower().lstrip(".")},
    )


def _refusing_confirm(_decision: RoutingDecision) -> Path | None:
    raise AssertionError("confirm() should not be called for this decision source")


class _RefusingClassifier:
    def classify(self, record: AnalysisRecord, category: str, existing_subfolders=None):
        raise AssertionError("classifier should not be called when a rule/learned match exists")


class _RefusingMemory:
    def suggest_subfolder(self, category: str, record: AnalysisRecord):
        raise AssertionError("memory should not be consulted when there's no category at all")

    def record_correction(self, *args, **kwargs) -> None:
        raise AssertionError("no correction should be recorded here")


class _RefusingRuleEngine:
    def evaluate(self, record: AnalysisRecord):
        raise AssertionError("rule engine should not be called for an ignored filename")


class _FixedSubfolderClassifier:
    """Always suggests the same raw (unvalidated) subfolder string --
    used to drive the classifier side of the pipeline without a real
    Ollama call. Deliberately accepts whatever string a test wants to
    check path_safety rejection end-to-end."""

    def __init__(self, subfolder: str, confidence: float = 0.8, reason: str = "test reason") -> None:
        self._subfolder = subfolder
        self._confidence = confidence
        self._reason = reason

    def classify(self, record: AnalysisRecord, category: str, existing_subfolders=None) -> SubfolderSuggestion:
        return SubfolderSuggestion(
            subfolder=self._subfolder, confidence=self._confidence, reason=self._reason
        )


def test_rule_match_commits_without_needing_ai_at_all(tmp_path: Path, executor: Executor, db_conn) -> None:
    """A rule match works standalone -- no classifier configured, no
    learned history -- and still commits to the plain category root."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.txt"
    src.write_text("hello")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=None,
        executor=executor,
        confirm=_refusing_confirm,
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Text" / "notes.txt").exists()


def test_no_rule_match_leaves_file_untouched_and_never_calls_ai(
    tmp_path: Path, executor: Executor
) -> None:
    """Deliberate behavior under the hierarchical model: the AI never
    invents a category. An extension with no matching rule has no
    category at all, so memory/classifier are never even consulted."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "mystery.xyz"
    src.write_text("data")

    result = route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=_RefusingMemory(),
        classifier=_RefusingClassifier(),
        executor=executor,
        confirm=_refusing_confirm,
    )

    assert result == src
    assert src.exists()


def test_rule_engine_never_overridden_even_with_a_classifier_present(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    """A rule match always determines the category; the AI is only ever
    asked for a subfolder *within* it, never a different destination."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "photo.jpg"
    src.write_bytes(b"fake jpeg")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier(""),  # no subfolder suggested
        executor=executor,
        confirm=_refusing_confirm,  # empty suggestion needs no confirmation
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Images" / "photo.jpg").exists()


def test_valid_nested_subfolder_suggestion_is_accepted(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("meeting notes")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=executor,
        confirm=lambda decision: decision.dest_path.parent,  # accept as suggested
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Documents" / "Work" / "Meetings" / "notes.pdf").exists()


def test_unicode_subfolder_suggestion_is_accepted(tmp_path: Path, executor: Executor, db_conn) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("notas de la reunion")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Café/Résumé"),
        executor=executor,
        confirm=lambda decision: decision.dest_path.parent,
    )

    assert (tmp_path / "organized" / "Documents" / "Café" / "Résumé" / "notes.pdf").exists()


@pytest.mark.parametrize(
    "malicious_subfolder",
    [
        "../../../etc",
        "/etc/passwd",
        "C:\\Users\\me",
        "CON",
        "Work//Meetings",
        "",
    ],
)
def test_invalid_or_empty_ai_subfolder_falls_back_to_category_only(
    malicious_subfolder: str, tmp_path: Path, executor: Executor, db_conn
) -> None:
    """path_safety rejects the suggestion (or it's genuinely empty); either
    way the file must land in the plain category root, never raise, and
    never need a confirm prompt for something that isn't a real suggestion."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier(malicious_subfolder),
        executor=executor,
        confirm=_refusing_confirm,  # must never be asked to confirm a rejected/empty suggestion
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Documents" / "notes.pdf").exists()


def test_learned_subfolder_short_circuits_the_classifier(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "new_report.pdf"
    src.write_text("data")

    memory = CorrectionStore(db_conn)
    memory.record_correction(_record(Path("/anything.pdf")), category="Documents", subfolder="Finance/Reports")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=memory,
        classifier=_RefusingClassifier(),
        executor=executor,
        confirm=_refusing_confirm,
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Documents" / "Finance" / "Reports" / "new_report.pdf").exists()


def test_learned_empty_subfolder_also_short_circuits_the_classifier(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    """A learned correction can also say "no subfolder needed" -- that
    must still skip the classifier, not just a nonempty learned value."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    memory = CorrectionStore(db_conn)
    memory.record_correction(_record(Path("/anything.pdf")), category="Documents", subfolder="")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=memory,
        classifier=_RefusingClassifier(),
        executor=executor,
        confirm=_refusing_confirm,
    )

    assert (tmp_path / "organized" / "Documents" / "notes.pdf").exists()


def test_overridden_ai_suggestion_moves_there_and_learns_relative_subfolder(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")
    organize_root = tmp_path / "organized"

    memory = CorrectionStore(db_conn)
    route_file(
        _record(src),
        rule_engine=RuleEngine(organize_root),
        memory=memory,
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=executor,
        confirm=lambda decision: organize_root / "Documents" / "Engineering" / "Design",
    )

    assert (organize_root / "Documents" / "Engineering" / "Design" / "notes.pdf").exists()
    assert not (organize_root / "Documents" / "Work" / "Meetings" / "notes.pdf").exists()

    # Per requirement 8: only the relative subfolder is stored, not an
    # absolute path -- "Engineering/Design", never
    # ".../organized/Documents/Engineering/Design".
    learned = memory.suggest_subfolder("Documents", _record(Path("/other.pdf")))
    assert learned == "Engineering/Design"


def test_override_outside_the_category_moves_the_file_but_is_not_learned(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    """A human can still send a file anywhere they want via the confirm
    prompt (unchanged from today), but a destination outside the category
    directory can't be expressed as "(category, subfolder)" -- it isn't
    learned from, it just isn't a subfolder relationship."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")
    elsewhere = tmp_path / "SomewhereElseEntirely"

    memory = CorrectionStore(db_conn)
    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=memory,
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=executor,
        confirm=lambda decision: elsewhere,
    )

    assert (elsewhere / "notes.pdf").exists()
    assert memory.suggest_subfolder("Documents", _record(Path("/other.pdf"))) is None


def test_declined_ai_suggestion_leaves_file_in_category_root_uncommitted(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=executor,
        confirm=lambda decision: None,  # user declines entirely
    )

    # Declining an AI subfolder suggestion still means "just use the
    # category" for this design -- the move to the plain category root
    # still happens (same as if the AI had suggested nothing at all).
    assert not src.exists()
    assert (tmp_path / "organized" / "Documents" / "notes.pdf").exists()
    assert not (tmp_path / "organized" / "Documents" / "Work" / "Meetings" / "notes.pdf").exists()


def test_collision_handling_still_applies_to_nested_subfolder_destinations(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    nested = tmp_path / "organized" / "Documents" / "Work" / "Meetings"
    nested.mkdir(parents=True)
    (nested / "notes.pdf").write_text("original content, must survive")

    src = inbox / "notes.pdf"
    src.write_text("new incoming file")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=executor,
        confirm=lambda decision: decision.dest_path.parent,
    )

    assert (nested / "notes.pdf").read_text() == "original content, must survive"
    assert (nested / "notes (1).pdf").read_text() == "new incoming file"


def test_dry_run_previews_a_nested_subfolder_move_without_moving_anything(
    tmp_path: Path, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    dry_executor = Executor(db_conn, dry_run=True)
    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=dry_executor,
        confirm=lambda decision: decision.dest_path.parent,
    )

    assert src.exists()
    assert not (tmp_path / "organized").exists()
    row = db_conn.execute("SELECT status, dest_path FROM journal").fetchone()
    assert row["status"] == "pending"
    assert row["dest_path"].endswith("Work/Meetings/notes.pdf")


def test_undo_after_a_nested_subfolder_move_restores_the_original_file(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("original data")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=executor,
        confirm=lambda decision: decision.dest_path.parent,
    )
    nested_dest = tmp_path / "organized" / "Documents" / "Work" / "Meetings" / "notes.pdf"
    assert nested_dest.exists()

    row = db_conn.execute("SELECT id FROM journal WHERE status = 'committed'").fetchone()
    executor.undo(row["id"])

    assert src.exists()
    assert src.read_text() == "original data"
    assert not nested_dest.exists()


def test_noninteractive_mode_never_blocks_and_places_file_in_category_root(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Work/Meetings"),
        executor=executor,
        confirm=noninteractive_confirm,
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Documents" / "notes.pdf").exists()
    assert not (tmp_path / "organized" / "Documents" / "Work" / "Meetings" / "notes.pdf").exists()


def test_os_metadata_files_are_ignored_entirely(tmp_path: Path, executor: Executor) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / ".DS_Store"
    src.write_bytes(b"binary macOS metadata")

    result = route_file(
        _record(src),
        rule_engine=_RefusingRuleEngine(),
        memory=_RefusingMemory(),
        classifier=_RefusingClassifier(),
        executor=executor,
        confirm=_refusing_confirm,
    )

    assert result == src
    assert src.exists()


def test_noninteractive_confirm_always_declines_without_blocking() -> None:
    decision = RoutingDecision(
        src_path=Path("/inbox/notes.pdf"),
        dest_path=Path("/organized/Documents/Work/Meetings/notes.pdf"),
        reason="AI suggested subfolder",
        source=DecisionSource.CLASSIFIER,
        category="Documents",
        confidence=0.9,
    )

    assert noninteractive_confirm(decision) is None


def _classifier_decision(confidence: float) -> RoutingDecision:
    return RoutingDecision(
        src_path=Path("/inbox/notes.pdf"),
        dest_path=Path("/organized/Documents/Work/Meetings/notes.pdf"),
        reason="AI suggested subfolder",
        source=DecisionSource.CLASSIFIER,
        category="Documents",
        confidence=confidence,
    )


def test_auto_accept_confirm_applies_suggestions_at_or_above_threshold() -> None:
    confirm = make_auto_accept_confirm(threshold=0.7)

    assert confirm(_classifier_decision(0.9)) == Path("/organized/Documents/Work/Meetings")
    assert confirm(_classifier_decision(0.7)) == Path("/organized/Documents/Work/Meetings")


def test_auto_accept_confirm_declines_suggestions_below_threshold() -> None:
    confirm = make_auto_accept_confirm(threshold=0.7)

    assert confirm(_classifier_decision(0.69)) is None
    assert confirm(_classifier_decision(0.1)) is None


def test_auto_accept_end_to_end_moves_high_confidence_suggestion_without_learning(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    memory = CorrectionStore(db_conn)
    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=memory,
        classifier=_FixedSubfolderClassifier("Work/Meetings", confidence=0.9),
        executor=executor,
        confirm=make_auto_accept_confirm(threshold=0.7),
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Documents" / "Work" / "Meetings" / "notes.pdf").exists()
    # Accepted exactly as suggested (no human override) -- not learned from,
    # same as accepting a prompt normally.
    assert memory.suggest_subfolder("Documents", _record(Path("/other.pdf"))) is None


def test_auto_accept_end_to_end_declines_low_confidence_suggestion(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    route_file(
        _record(src),
        rule_engine=RuleEngine(tmp_path / "organized"),
        memory=CorrectionStore(db_conn),
        classifier=_FixedSubfolderClassifier("Work/Meetings", confidence=0.3),
        executor=executor,
        confirm=make_auto_accept_confirm(threshold=0.7),
    )

    assert not src.exists()
    assert (tmp_path / "organized" / "Documents" / "notes.pdf").exists()
    assert not (tmp_path / "organized" / "Documents" / "Work" / "Meetings" / "notes.pdf").exists()


class _VaryingSubfolderClassifier:
    """Returns a different subfolder suggestion each call -- stands in
    for real LLM non-determinism across repeated calls on the same file."""

    def __init__(self, subfolders: list[str], confidence: float = 0.8) -> None:
        self._subfolders = iter(subfolders)
        self._confidence = confidence

    def classify(self, record: AnalysisRecord, category: str, existing_subfolders=None) -> SubfolderSuggestion:
        return SubfolderSuggestion(
            subfolder=next(self._subfolders), confidence=self._confidence, reason="varies"
        )


def test_file_already_in_a_subfolder_is_never_reclassified(
    tmp_path: Path, executor: Executor
) -> None:
    """A file resting in ANY subfolder under its category -- regardless
    of how it got there -- must never be re-classified. organize_root is
    commonly nested inside the watched directory, so this file's own
    presence there would otherwise re-trigger classification forever."""
    organize_root = tmp_path / "organized"
    nested = organize_root / "Documents" / "Work" / "Meetings"
    nested.mkdir(parents=True)
    existing = nested / "notes.pdf"
    existing.write_text("already organized, must not move")

    result = route_file(
        _record(existing),
        rule_engine=RuleEngine(organize_root),
        memory=_RefusingMemory(),
        classifier=_RefusingClassifier(),
        executor=executor,
        confirm=_refusing_confirm,
    )

    assert result == existing
    assert existing.exists()
    assert existing.read_text() == "already organized, must not move"


def test_repeated_route_file_calls_never_bounce_a_file_between_subfolders(
    tmp_path: Path, executor: Executor, db_conn
) -> None:
    """Regression test for a live bug: a file auto-accepted into a
    subfolder, then reprocessed again (simulating the watcher noticing
    the move itself as a new event), bounced into a second, different
    subfolder -- because the classifier isn't perfectly deterministic
    across calls. The fix: once a file is in a subfolder, it's never
    reclassified, no matter how many more times route_file() sees it."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = inbox / "notes.pdf"
    src.write_text("data")

    classifier = _VaryingSubfolderClassifier(["Work/Meetings", "Finance/Reports", "Archive/Old"])
    memory = CorrectionStore(db_conn)
    rule_engine = RuleEngine(tmp_path / "organized")
    confirm = make_auto_accept_confirm(threshold=0.7)

    first_path = route_file(
        _record(src), rule_engine=rule_engine, memory=memory, classifier=classifier,
        executor=executor, confirm=confirm,
    )
    assert first_path == tmp_path / "organized" / "Documents" / "Work" / "Meetings" / "notes.pdf"
    assert first_path.exists()

    # Re-process the file at its new location, as the watcher would after
    # noticing its own move -- must be a complete no-op.
    second_path = route_file(
        _record(first_path), rule_engine=rule_engine, memory=memory, classifier=classifier,
        executor=executor, confirm=confirm,
    )
    assert second_path == first_path
    assert first_path.exists()

    # And a third time, for good measure -- the classifier still has a
    # third answer queued up; it must never be reached.
    third_path = route_file(
        _record(first_path), rule_engine=rule_engine, memory=memory, classifier=classifier,
        executor=executor, confirm=confirm,
    )
    assert third_path == first_path
