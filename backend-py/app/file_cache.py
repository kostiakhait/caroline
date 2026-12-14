"""A parsed file, kept while the file is unchanged.

2026-12-14: the backend was killed as hung by its own supervisor. Code on the event loop parsed files of 650-800 KB again for every
topic asked about and every letter listed; the loop stood still for half a minute. A file is now parsed once per version.

The caller gets the kept object itself: one that changes it writes it back and calls remember()."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

_kept: dict[tuple[str, Any], tuple[tuple[int, int], Any]] = {}


def _version(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def read(path: Path, parse: Callable[[str], Any], default: Callable[[], Any]) -> Any:
    """parse(text) of the file, or default() when it is missing or cannot be parsed."""
    version = _version(path)
    if version is None:
        return default()
    key = (str(path), parse)
    kept = _kept.get(key)
    if kept is not None and kept[0] == version:
        return kept[1]
    try:
        value = parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return default()
    _kept[key] = (version, value)
    return value


def remember(path: Path, parse: Callable[[str], Any], value: Any) -> None:
    """After the caller wrote `value` to the file: it need not be parsed again."""
    version = _version(path)
    if version is not None:
        _kept[(str(path), parse)] = (version, value)
