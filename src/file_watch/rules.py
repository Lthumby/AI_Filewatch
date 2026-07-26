"""M3 — determines the top-level category for unambiguous files.

Sits on top of M0: because every proposal still flows through the
Executor's journal, this rule set can be iterated on aggressively without
risk. The category chosen here is final and absolute — the AI Classifier
(M4) may only suggest an optional subfolder *within* it (see pipeline.py),
never a different category. Files with no matching rule have no category
at all and are left for manual review; the AI never invents one.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from file_watch.interfaces import AnalysisRecord, DecisionSource, RoutingDecision


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    extensions: frozenset[str]
    dest_subdir: str


def default_rules() -> list[Rule]:
    """A reasonable starting category set. Adjust freely — this is
    configuration, not architecture."""
    return [
        Rule("documents", frozenset({"pdf", "doc", "docx", "odt", "rtf"}), "Documents"),
        Rule("spreadsheets", frozenset({"xls", "xlsx", "csv", "ods"}), "Spreadsheets"),
        Rule(
            "images",
            frozenset({"jpg", "jpeg", "png", "gif", "bmp", "heic", "webp", "tiff"}),
            "Images",
        ),
        Rule("archives", frozenset({"zip", "tar", "gz", "tgz", "rar", "7z"}), "Archives"),
        Rule("installers", frozenset({"dmg", "pkg", "exe", "msi", "deb", "rpm"}), "Installers"),
        Rule("text", frozenset({"txt", "md", "log"}), "Text"),
        Rule("code", frozenset({"py", "js", "ts", "java", "c", "cpp", "go", "rs", "sh"}), "Code"),
    ]


class RuleEngine:
    """Routes by file extension against a set of mutually exclusive
    categories rooted at `base_dir`."""

    def __init__(self, base_dir: Path, rules: list[Rule] | None = None) -> None:
        self._base_dir = base_dir
        self._rules = rules if rules is not None else default_rules()
        self._by_extension: dict[str, Rule] = {}
        for rule in self._rules:
            for ext in rule.extensions:
                existing = self._by_extension.get(ext)
                if existing is not None:
                    raise ValueError(
                        f"extension '.{ext}' claimed by both '{existing.name}' and "
                        f"'{rule.name}' — rules must be mutually exclusive"
                    )
                self._by_extension[ext] = rule

    def evaluate(self, record: AnalysisRecord) -> RoutingDecision | None:
        suffix = record.metadata.get("suffix", "")
        rule = self._by_extension.get(suffix)
        if rule is None:
            return None

        dest_dir = self._base_dir / rule.dest_subdir
        return RoutingDecision(
            src_path=record.path,
            dest_path=dest_dir / record.path.name,
            reason=f"'.{suffix}' matched rule '{rule.name}'",
            source=DecisionSource.RULE,
            category=rule.dest_subdir,
        )
