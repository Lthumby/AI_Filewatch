from __future__ import annotations

from pathlib import Path

import pytest

from file_watch.path_safety import validate_relative_subfolder


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Work", Path("Work")),
        ("Work/Meetings", Path("Work/Meetings")),
        ("Taxes/2025", Path("Taxes/2025")),
        ("Personal/Recipes", Path("Personal/Recipes")),
        ("Manuals/Networking", Path("Manuals/Networking")),
        ("a/b/c", Path("a/b/c")),  # within default max_depth
    ],
)
def test_accepts_valid_nested_folders(raw: str, expected: Path) -> None:
    assert validate_relative_subfolder(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "..",
        "../escape",
        "Work/../../../etc",
        "Work/..",
        "./Work",
        "Work/./Meetings",
        "a/b/../../../../c",
    ],
)
def test_rejects_path_traversal(raw: str) -> None:
    assert validate_relative_subfolder(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "/etc/passwd",
        "/Work/Meetings",
        "//server/share",
        "/",
    ],
)
def test_rejects_absolute_posix_paths(raw: str) -> None:
    assert validate_relative_subfolder(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "C:\\Users\\me",
        "C:/Users/me",
        "D:\\Work",
        "\\\\server\\share",
        "Work\\Meetings",  # backslash anywhere, not just at the start
    ],
)
def test_rejects_windows_style_paths(raw: str) -> None:
    assert validate_relative_subfolder(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "CON",
        "con",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "com9",
        "LPT1",
        "lpt9",
        "Work/CON",
        "CON.",
        "CON ",
    ],
)
def test_rejects_reserved_windows_device_names(raw: str) -> None:
    assert validate_relative_subfolder(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "Work//Meetings",
        "//Work",
        "Work//",
        "///",
    ],
)
def test_rejects_duplicate_or_stray_separators(raw: str) -> None:
    assert validate_relative_subfolder(raw) is None


@pytest.mark.parametrize("raw", ["", "   ", None])
def test_rejects_empty_output(raw) -> None:
    assert validate_relative_subfolder(raw) is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Café/Résumé", Path("Café/Résumé")),
        ("日本語/フォルダ", Path("日本語/フォルダ")),
        ("Работа/Встречи", Path("Работа/Встречи")),
        ("emoji-📁", Path("emoji-📁")),
    ],
)
def test_accepts_unicode_folder_names(raw: str, expected: Path) -> None:
    assert validate_relative_subfolder(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "~",
        "~/Work",
        "Work/~root",
        "$HOME/Work",
        "%APPDATA%/Work",
        "Work/${VAR}",
    ],
)
def test_rejects_home_and_env_var_expansion(raw: str) -> None:
    assert validate_relative_subfolder(raw) is None


@pytest.mark.parametrize(
    "raw",
    [
        "Work<>:\"|?*",
        "Work<Meetings",
        'Work"Meetings',
        "Work|Meetings",
        "Work?Meetings",
        "Work*Meetings",
        "Work\x00Meetings",
        "Work\x01Meetings",
    ],
)
def test_rejects_invalid_characters(raw: str) -> None:
    assert validate_relative_subfolder(raw) is None


def test_rejects_excessively_deep_nesting() -> None:
    assert validate_relative_subfolder("a/b/c/d", max_depth=3) is None
    assert validate_relative_subfolder("a/b/c", max_depth=3) == Path("a/b/c")


def test_rejects_path_exceeding_total_length_limit() -> None:
    long_component = "x" * 50
    raw = f"{long_component}/{long_component}"  # over a small custom limit
    assert validate_relative_subfolder(raw, max_total_length=50) is None
    assert validate_relative_subfolder(raw, max_total_length=200) == Path(raw)


def test_rejects_component_exceeding_length_limit() -> None:
    raw = "x" * 200
    assert validate_relative_subfolder(raw, max_component_length=100) is None


def test_never_raises_on_garbage_input() -> None:
    """The contract is "never raises" -- not every weird input is
    necessarily *invalid* (a lone surrogate is an unusual but real string
    and isn't on any blocklist), but none of them may ever propagate an
    exception out of this function, per requirement 5."""
    garbage = ["\ud800", "a" * 100_000, "\n\t\r", 12345, [], {}, object(), None]
    for item in garbage:
        validate_relative_subfolder(item)  # must not raise, whatever it returns


@pytest.mark.parametrize("item", [12345, 3.14, [], {}, object(), True])
def test_rejects_non_string_types(item) -> None:
    assert validate_relative_subfolder(item) is None


def test_whitespace_only_and_giant_input_are_rejected() -> None:
    assert validate_relative_subfolder("\n\t\r") is None
    assert validate_relative_subfolder("a" * 100_000) is None
