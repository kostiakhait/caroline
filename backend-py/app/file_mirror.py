"""Small state files read inside the event loop without touching the disk (plan 1d, 2026-12-30).

On 29.12.2026, with two Blender builds loading the machine, a plain stat() or read_text() of a workspace file took 3-16 s
and held the whole event loop: the reminders (schedule.json), the cancelled reminders, the importance of tracks, the
tab's session id. Here a file read from the loop's thread is given from memory; a thread of its own looks at every file
read this way once a second (WATCH_INTERVAL_S) and takes in what changed on the disk. What this process writes itself
(note_written / note_removed after the write) is in memory at once, so a read after a write of ours is never older than
the write. A file changed by another process is seen within about a second.

Read from any other thread (a worker of asyncio.to_thread, a sync start-up path before the loop runs) the file is read
from the disk directly, as before, and memory is brought up to date with it.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

from app.logging_setup import log_event

WATCH_INTERVAL_S = 1.0
_UNKNOWN = (-1, -1)  # version of a text this process wrote: the watcher takes the real one from the disk, off the loop

_lock = threading.Lock()
# normcased path -> (version, text): version is (mtime_ns, size) or None for a missing file; text None when missing.
_kept: dict[str, tuple[tuple[int, int] | None, str | None]] = {}
_watcher: threading.Thread | None = None


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _version(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _read_disk(path: str) -> tuple[tuple[int, int] | None, str | None]:
    version = _version(path)
    if version is None:
        return None, None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None, None
    return version, text


def _on_loop_thread() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def read_text(path: Path | str) -> str | None:
    """The file's text, or None when it is missing or cannot be read."""
    key = _key(path)
    if _on_loop_thread():
        with _lock:
            kept = _kept.get(key)
        if kept is not None:
            return kept[1]
        entry = _read_disk(key)          # the first read of this file: once, from the disk
        with _lock:
            _kept.setdefault(key, entry)
            text = _kept[key][1]
        _ensure_watcher()
        return text
    entry = _read_disk(key)
    with _lock:
        if key in _kept:
            _kept[key] = entry
    return entry[1]


def exists(path: Path | str) -> bool:
    return read_text(path) is not None


def note_written(path: Path | str, text: str) -> None:
    """After this process wrote `text` to `path`: memory holds it at once."""
    key = _key(path)
    with _lock:
        if key in _kept:
            _kept[key] = (_UNKNOWN, text)


def note_changed(path: Path | str) -> None:
    """After this process changed `path` in place (an append): the next read takes it from the disk."""
    key = _key(path)
    with _lock:
        _kept.pop(key, None)


def note_removed(path: Path | str) -> None:
    """After this process removed `path`."""
    key = _key(path)
    with _lock:
        if key in _kept:
            _kept[key] = (None, None)


def _ensure_watcher() -> None:
    global _watcher
    with _lock:
        if _watcher is not None and _watcher.is_alive():
            return
        _watcher = threading.Thread(target=_watch, name="file-mirror", daemon=True)
        _watcher.start()


def refresh_once() -> list[str]:
    """One look at every file kept: takes in those whose version on the disk differs. Returns their paths."""
    with _lock:
        keys = list(_kept)
    changed: list[str] = []
    for key in keys:
        version = _version(key)
        with _lock:
            kept = _kept.get(key)
        if kept is None or kept[0] == version:
            continue
        entry = _read_disk(key)
        with _lock:
            if _kept.get(key) is kept:   # a write of ours that came meanwhile is newer than what was read: it stays
                _kept[key] = entry
                changed.append(key)
    return changed


def _watch() -> None:
    while True:
        time.sleep(WATCH_INTERVAL_S)
        try:
            refresh_once()
        except Exception as exc:  # noqa: BLE001 -- the watcher must outlive any one bad file
            log_event("engine", "file_mirror_failed", error=f"{type(exc).__name__}: {exc}")


def _reset_for_tests() -> None:
    with _lock:
        _kept.clear()
