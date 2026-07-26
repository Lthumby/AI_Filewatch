from __future__ import annotations

from pathlib import Path

from file_watch.config import load_config


def test_load_config_expands_paths(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        f"""
watch_dirs = ["{tmp_path}/inbox"]
organize_root = "{tmp_path}/organized"
db_path = "{tmp_path}/fw.db"
dry_run = false
classifier_model = "qwen2.5"
"""
    )

    config = load_config(config_path)

    assert config["watch_dirs"] == [Path(f"{tmp_path}/inbox")]
    assert config["organize_root"] == Path(f"{tmp_path}/organized")
    assert config["db_path"] == Path(f"{tmp_path}/fw.db")
    assert config["dry_run"] is False
    assert config["classifier_model"] == "qwen2.5"


def test_load_config_parses_rules_override(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
watch_dirs = ["/inbox"]

[[rules]]
name = "logs"
extensions = ["log"]
dest_subdir = "Logs"
"""
    )

    config = load_config(config_path)

    assert len(config["rules"]) == 1
    rule = config["rules"][0]
    assert rule.name == "logs"
    assert rule.extensions == frozenset({"log"})
    assert rule.dest_subdir == "Logs"


def test_load_config_expands_tilde(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    config_path = tmp_path / "config.toml"
    config_path.write_text('watch_dirs = ["~/Downloads"]\norganize_root = "~/Organized"\n')

    config = load_config(config_path)

    assert config["watch_dirs"] == [tmp_path / "Downloads"]
    assert config["organize_root"] == tmp_path / "Organized"
