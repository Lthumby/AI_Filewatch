"""Runtime settings. One place to change before wiring components together.

Also supports loading overrides from a TOML file (stdlib `tomllib`, no new
dependency) so `file-watch watch --config ~/.file-watch/config.toml` can
run unattended — e.g. from the launchd service — without every setting
baked into a command line. CLI flags still take precedence over the config
file; the config file takes precedence over the hardcoded defaults below.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from file_watch.rules import Rule, default_rules

DATA_DIR = Path("data")

# Keys that are filesystem paths and need `~` expansion.
_PATH_KEYS = {"organize_root", "db_path", "log_path"}


@dataclass(slots=True)
class Settings:
    watch_dirs: list[Path]
    dry_run: bool = True
    db_path: Path = DATA_DIR / "file_watch.db"
    log_path: Path = DATA_DIR / "file_watch.log"

    # M3 rule engine: where categorized destinations are rooted, and the
    # rule set itself (see rules.default_rules for the starting category set).
    organize_root: Path = Path("organized")
    rules: list[Rule] = field(default_factory=default_rules)


def load_config(path: Path) -> dict:
    """Parse a TOML config file into a plain dict of Settings-shaped
    keyword arguments (watch_dirs/organize_root/etc, plus the classifier/
    embedding/vision model+host knobs cli.py reads directly). Unknown keys
    are passed through as-is; callers only use the ones they recognize."""
    with path.open("rb") as f:
        data = tomllib.load(f)

    result = dict(data)
    if "watch_dirs" in result:
        result["watch_dirs"] = [Path(p).expanduser() for p in result["watch_dirs"]]
    for key in _PATH_KEYS:
        if key in result:
            result[key] = Path(result[key]).expanduser()
    if "rules" in result:
        result["rules"] = [
            Rule(r["name"], frozenset(r["extensions"]), r["dest_subdir"]) for r in result["rules"]
        ]
    return result
