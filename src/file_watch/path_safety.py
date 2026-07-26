"""Validates AI-suggested relative subfolders before they are ever used to
build a filesystem path.

This is the single, dedicated place path-safety logic for AI subfolder
suggestions lives (see pipeline.py, which is the only caller). The
classifier's raw text output is never trusted and never used directly:
`validate_relative_subfolder()` either returns a clean, bounded, relative
`Path` safe to join under a category directory, or `None` — meaning "no
usable suggestion, fall back to the top-level category only." It never
raises, no matter what the model sends.
"""

from __future__ import annotations

import re
from pathlib import Path

DEFAULT_MAX_DEPTH = 4
DEFAULT_MAX_COMPONENT_LENGTH = 100
DEFAULT_MAX_TOTAL_LENGTH = 255

_RESERVED_WINDOWS_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
# Backslash is included: no Windows-style separators are ever accepted,
# regardless of platform -- a relative subfolder uses '/' only.
_INVALID_CHARS = set('<>:"|?*\\')
_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


def validate_relative_subfolder(
    raw: str | None,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_component_length: int = DEFAULT_MAX_COMPONENT_LENGTH,
    max_total_length: int = DEFAULT_MAX_TOTAL_LENGTH,
) -> Path | None:
    """A normalized, safe relative `Path` built from `raw`, or `None` if
    `raw` is blank, malformed, or fails any safety check. Never raises —
    any unexpected input is treated as "no usable suggestion", not an error.
    """
    try:
        return _validate(raw, max_depth, max_component_length, max_total_length)
    except Exception:
        return None


def _validate(
    raw: str | None, max_depth: int, max_component_length: int, max_total_length: int
) -> Path | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text:
        return None
    if len(text) > max_total_length:
        return None
    if "\x00" in text:
        return None
    if any(ord(ch) < 0x20 for ch in text):
        return None  # control characters
    if "\\" in text:
        return None  # no Windows-style separators or UNC paths (\\server\share)
    if "~" in text:
        return None  # no home-directory expansion
    if "$" in text or "%" in text:
        return None  # no environment-variable expansion syntax ($VAR, %VAR%)
    if _DRIVE_LETTER_RE.match(text):
        return None  # "C:", "D:\...", etc.
    if text.startswith("/"):
        return None  # absolute POSIX path (also catches "//server/share")
    for bad_char in _INVALID_CHARS:
        if bad_char in text:
            return None

    components = text.split("/")
    if len(components) > max_depth:
        return None

    cleaned: list[str] = []
    for component in components:
        if component == "":
            return None  # leading/trailing/duplicate separator
        if component in (".", ".."):
            return None  # path traversal / no-op segment
        if len(component) > max_component_length:
            return None
        # Windows treats "CON", "CON.", and "CON " (trailing dots/spaces)
        # as all referring to the same reserved device name.
        if component.rstrip(" .").upper() in _RESERVED_WINDOWS_NAMES:
            return None
        cleaned.append(component)

    candidate = Path(*cleaned)

    # Defense in depth: verify structurally (no filesystem access, so no
    # symlink/case-folding surprises) that the path we're about to hand
    # back truly cannot escape wherever the caller joins it under.
    if candidate.is_absolute():
        return None
    if any(part in (".", "..") for part in candidate.parts):
        return None

    return candidate
