"""Routes one analyzed file through the Rule Engine, then optionally
refines the destination with a learned or AI-suggested subfolder, then
executes the result. Pulled out of cli.py so the approval/correction-
capture logic can be unit tested without driving the watcher loop.

    Rule Engine (top-level category, final and absolute)
        -> learned subfolder (auto-applied, already vetted by a human)
        -> AI Classifier subfolder suggestion (only if no learned one)
        -> path_safety.validate_relative_subfolder() (never trusts the model)
        -> confirm (only for a fresh, *valid* AI suggestion)
        -> Executor

The Rule Engine's category is never overridden by the AI or by learned
history — both only ever refine *where inside that category* a file goes.
A file with no matching rule has no category at all and is left for
manual review; nothing invents one on its behalf. This is a deliberate
change from the old M4 behavior, where an unmatched file could be
AI-classified into any category from scratch — under the hierarchical
model the AI never chooses top-level categories, full stop.

A file already resting in *any* subfolder under its category is never
re-classified, no matter how many more times this function is called for
it (see the early-return in route_file). This matters because
organize_root commonly lives inside the watched directory itself, so
every move creates a new filesystem event that re-enters this same
function — without the check, a non-deterministic AI answer could keep
re-suggesting a different subfolder and bounce a file between them
indefinitely once auto-accept is in play.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from file_watch.executor import Executor
from file_watch.interfaces import AIClassifier, AnalysisRecord, DecisionSource, RoutingDecision
from file_watch.memory import CorrectionStore
from file_watch.path_safety import validate_relative_subfolder
from file_watch.rules import RuleEngine

logger = logging.getLogger(__name__)

Confirm = Callable[[RoutingDecision], "Path | None"]

# OS-generated metadata files that show up in almost every real-world
# folder and are never meaningful to route or search. A live run against
# ~/Downloads hit .DS_Store within seconds of starting, sent it to the AI
# classifier, and (see noninteractive_confirm below) that's exactly the
# kind of file this list exists to filter out before it ever gets there.
IGNORED_FILENAMES = {".DS_Store", "Thumbs.db", "desktop.ini", ".localized"}


def default_confirm(decision: RoutingDecision) -> Path | None:
    """Ask on the terminal. Returns the destination directory to use, or
    None to skip the file entirely (no move performed). Only appropriate
    when a human is actually there to answer — see noninteractive_confirm
    for unattended runs."""
    import click

    click.echo(
        f"AI suggests: {decision.src_path.name} -> {decision.dest_path.parent} "
        f"(confidence={decision.confidence:.2f}, reason: {decision.reason})"
    )
    response = click.prompt(
        "Accept? [y]es / [n]o / or type a destination folder", default="y"
    ).strip()

    lowered = response.lower()
    if lowered in ("y", "yes", ""):
        return decision.dest_path.parent
    if lowered in ("n", "no"):
        return None
    return Path(response).expanduser()


def noninteractive_confirm(decision: RoutingDecision) -> Path | None:
    """For headless/unattended runs (a background service, no terminal
    attached): never blocks waiting for input. Always declines — the file
    goes into the category root rather than risk hanging forever on a
    prompt nobody can answer. A live launchd run did exactly that before
    this existed: it hit an AI-classified file and hung indefinitely on
    click.prompt() with no stdin to read from. Run an interactive
    `file-watch watch` session to actually clear files that land here,
    or use make_auto_accept_confirm() to apply confident suggestions
    automatically instead of always declining."""
    logger.info(
        "non-interactive: skipping AI subfolder suggestion for %s (would move to %s)",
        decision.src_path,
        decision.dest_path.parent,
    )
    return None


def make_auto_accept_confirm(threshold: float) -> Confirm:
    """For unattended runs where you've decided to trust the AI's
    subfolder suggestions above `threshold`: applies them automatically,
    no human review. Below threshold, declines -- same as
    noninteractive_confirm -- a low-confidence guess isn't accepted just
    because nobody's there to catch it.

    This trades away human-in-the-loop review for *subfolder placement*
    specifically. It does not touch the two guarantees the hierarchical
    design is actually built on: the top-level category is still
    exclusively Rule Engine-determined (this function is never even
    consulted for that), and every move this accepts is still an
    ordinary Executor proposal, journaled and reversible via
    `file-watch undo` exactly like any other move."""

    def confirm(decision: RoutingDecision) -> Path | None:
        if decision.confidence >= threshold:
            logger.info(
                "auto-accept: applying AI subfolder suggestion for %s -> %s "
                "(confidence=%.2f >= threshold=%.2f)",
                decision.src_path,
                decision.dest_path.parent,
                decision.confidence,
                threshold,
            )
            return decision.dest_path.parent
        logger.info(
            "auto-accept: declining low-confidence AI subfolder suggestion for %s "
            "(confidence=%.2f < threshold=%.2f)",
            decision.src_path,
            decision.confidence,
            threshold,
        )
        return None

    return confirm


def route_file(
    record: AnalysisRecord,
    *,
    rule_engine: RuleEngine,
    memory: CorrectionStore,
    classifier: AIClassifier | None,
    executor: Executor,
    confirm: Confirm = default_confirm,
) -> Path:
    """Returns the file's location after processing: the resolved
    destination if it was moved (which may differ from the proposed one if
    the Executor had to dodge a name collision — see executor.py), or its
    original path if it was left in place."""
    if record.path.name in IGNORED_FILENAMES:
        return record.path

    decision = rule_engine.evaluate(record)
    if decision is None:
        return record.path  # no rule, no category: nothing else applies

    category_dir = decision.dest_path.parent
    filename = decision.dest_path.name
    dest_path = decision.dest_path  # default: the category root

    if record.path.parent != category_dir and category_dir in record.path.parents:
        # Already resting in a subfolder under this category -- from a
        # rule, learned history, or a prior AI suggestion, doesn't matter
        # which. Never re-classify it again. Without this, a file inside
        # organize_root (itself commonly watched, since it's usually a
        # subfolder of the watched directory) re-triggers this same
        # function every time its own move creates a new filesystem
        # event -- and since the AI isn't perfectly deterministic across
        # repeat calls, auto-accept could keep re-suggesting a *different*
        # subfolder and bouncing the file between them indefinitely. A
        # live run demonstrated exactly that before this check existed.
        return record.path

    learned_subfolder = memory.suggest_subfolder(decision.category, record)
    if learned_subfolder is not None:
        # Already vetted by a prior human correction -- auto-apply, no
        # confirm, exactly like a rule match. Note this may be "" (history
        # says "no subfolder"), which is a meaningful, deliberate result.
        validated = validate_relative_subfolder(learned_subfolder)
        if validated is not None:
            dest_path = category_dir / validated / filename
    elif classifier is not None:
        suggestion = classifier.classify(
            record, decision.category, existing_subfolders=_list_existing_subfolders(category_dir)
        )
        validated = (
            validate_relative_subfolder(suggestion.subfolder) if suggestion is not None else None
        )
        if validated is not None:
            candidate_dir = category_dir / validated
            candidate_decision = RoutingDecision(
                src_path=record.path,
                dest_path=candidate_dir / filename,
                reason=suggestion.reason,
                source=DecisionSource.CLASSIFIER,
                category=decision.category,
                confidence=suggestion.confidence,
            )
            chosen_dir = confirm(candidate_decision)
            if chosen_dir is not None:
                dest_path = chosen_dir / filename
                if chosen_dir != candidate_dir:
                    _record_subfolder_correction(memory, record, decision.category, category_dir, chosen_dir)
            # else: declined -- dest_path stays at the category root default

    entry = executor.propose(decision.src_path, dest_path, decision.reason)
    executor.commit(entry.id)
    return executor.get_entry(entry.id).dest_path


def _record_subfolder_correction(
    memory: CorrectionStore,
    record: AnalysisRecord,
    category: str,
    category_dir: Path,
    chosen_dir: Path,
) -> None:
    """Store the user's override as a subfolder relative to the category
    directory. If they picked a folder outside the category entirely, that
    can't be expressed as "(category, subfolder)" — the move still happens
    (the user's explicit choice is always respected), it just isn't
    learned from, same as today's behavior for out-of-category overrides."""
    try:
        relative = chosen_dir.relative_to(category_dir)
    except ValueError:
        return
    subfolder = "" if str(relative) == "." else str(relative)
    memory.record_correction(record, category, subfolder)


DEFAULT_MAX_EXISTING_SUBFOLDERS = 30


def _list_existing_subfolders(category_dir: Path, max_entries: int = DEFAULT_MAX_EXISTING_SUBFOLDERS) -> list[str]:
    """Relative subfolder paths already used under category_dir (e.g.
    "Work/Meetings"), most-recently-modified first, capped so the prompt
    stays a reasonable size. This is what lets the classifier reuse an
    existing name instead of inventing a near-duplicate one -- a missing
    or unreadable directory just means no existing names to suggest,
    never an error; this is context for the AI, not a safety path."""
    if not category_dir.is_dir():
        return []
    try:
        subdirs = [p for p in category_dir.rglob("*") if p.is_dir()]
        subdirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    return [str(p.relative_to(category_dir)) for p in subdirs[:max_entries]]
