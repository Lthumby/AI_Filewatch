from __future__ import annotations

from pathlib import Path

import pytest

from file_watch.interfaces import AnalysisRecord, DecisionSource
from file_watch.rules import Rule, RuleEngine, default_rules


def _record(path: Path) -> AnalysisRecord:
    return AnalysisRecord(
        path=path,
        mime_type="application/octet-stream",
        size_bytes=0,
        metadata={"suffix": path.suffix.lower().lstrip(".")},
    )


@pytest.mark.parametrize(
    "filename,expected_subdir",
    [
        ("report.pdf", "Documents"),
        ("budget.xlsx", "Spreadsheets"),
        ("photo.jpg", "Images"),
        ("backup.zip", "Archives"),
        ("app.dmg", "Installers"),
        ("notes.txt", "Text"),
        ("script.py", "Code"),
    ],
)
def test_default_rules_route_known_extensions(filename: str, expected_subdir: str) -> None:
    base_dir = Path("/organized")
    engine = RuleEngine(base_dir)

    decision = engine.evaluate(_record(Path(f"/inbox/{filename}")))

    assert decision is not None
    assert decision.dest_path == base_dir / expected_subdir / filename
    assert decision.source is DecisionSource.RULE


def test_unmatched_extension_returns_none() -> None:
    engine = RuleEngine(Path("/organized"))

    decision = engine.evaluate(_record(Path("/inbox/mystery.xyz")))

    assert decision is None


def test_rules_must_be_mutually_exclusive() -> None:
    conflicting = [
        Rule("a", frozenset({"pdf"}), "A"),
        Rule("b", frozenset({"pdf"}), "B"),
    ]

    with pytest.raises(ValueError):
        RuleEngine(Path("/organized"), rules=conflicting)


def test_default_rules_returns_a_fresh_list_each_call() -> None:
    # Settings uses this as a dataclass default_factory; it must not share
    # mutable state across Settings instances.
    a = default_rules()
    b = default_rules()
    assert a is not b
    assert a == b
