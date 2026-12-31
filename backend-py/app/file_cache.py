"""A parsed file, kept while the file is unchanged.

2026-12-14: the backend was killed as hung by its own supervisor. Code on the event loop parsed files of 650-800 KB again for every
topic asked about and every letter listed; the loop stood still for half a minute. A file is now parsed once per version.

The caller gets the kept object itself: one that changes it writes it back and calls remember()."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from app import file_mirror

# (path, parse) -> (the text that was parsed, the value). The text comes from app/file_mirror.py: in the event loop from
# memory, never from the disk (2026-12-30, plan 1d: on 29.12 a stat() of a file here held the loop for seconds).
_kept: dict[tuple[str, Any], tuple[str, Any]] = {}


def read(path: Path, parse: Callable[[str], Any], default: Callable[[], Any]) -> Any:
    """parse(text) of the file, or default() when it is missing or cannot be parsed."""
    text = file_mirror.read_text(path)
    if text is None:
        return default()
    key = (str(path), parse)
    kept = _kept.get(key)
    if kept is not None and (kept[0] is text or kept[0] == text):
        return kept[1]
    try:
        value = parse(text)
    except ValueError:
        return default()
    _kept[key] = (text, value)
    return value


def remember(path: Path, parse: Callable[[str], Any], value: Any, text: str | None = None) -> None:
    """After the caller wrote `value` to the file (as `text`): it need not be parsed again."""
    if text is None:
        text = file_mirror.read_text(path)
    else:
        file_mirror.note_written(path, text)
    if text is not None:
        _kept[(str(path), parse)] = (text, value)
