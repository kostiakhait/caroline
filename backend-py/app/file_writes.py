"""State files written off the main loop, and only when what is written changed (2026-12-23).

The SMS and contacts copies of the phones, the Telegram "seen" marks and the calendar watch state were written whole,
on a timer, inside the event loop: every write held the loop (event_loop_blocked, up to 41 s on 22.12, ~175 times an
evening). Here the write goes to a worker thread; a text equal to the one last written by this process is not written
again; writes of one path keep their order, and of several quick ones only the newest is written.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

from app.logging_setup import log_event

_lock = threading.Lock()
_last_written: dict[str, str] = {}
_wanted: dict[str, str] = {}
_busy: set[str] = set()


def _key(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _write_now(path: Path, text: str) -> bool:
    """Writes `text` (atomically: a temporary file, then a rename) unless it is what was last written. Blocking."""
    key = _key(path)
    if _last_written.get(key) == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    _last_written[key] = text
    return True


def write_text_now(path: Path | str, text: str) -> bool:
    """Blocking write for code outside the loop (or a store's synchronous save), kept in the same record of what was
    last written, so a later off-loop write compares with the truth."""
    path = Path(path)
    key = _key(path)
    with _lock:
        _wanted.pop(key, None)
    return _write_now(path, text)


def _drain(path: Path) -> None:
    key = _key(path)
    while True:
        with _lock:
            text = _wanted.pop(key, None)
            if text is None:
                _busy.discard(key)
                return
        try:
            _write_now(path, text)
        except OSError as exc:
            log_event("engine", "state_file_write_failed", path=path.name, error=str(exc)[:200])


def write_text_soon(path: Path | str, text: str) -> None:
    """From code running in the event loop: the write happens on a worker thread. Without a running loop it is
    written at once."""
    path = Path(path)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            _write_now(path, text)
        except OSError as exc:
            log_event("engine", "state_file_write_failed", path=path.name, error=str(exc)[:200])
        return
    key = _key(path)
    with _lock:
        _wanted[key] = text
        if key in _busy:
            return
        _busy.add(key)
    loop.run_in_executor(None, _drain, path)


async def write_json(path: Path | str, data: Any, **dumps: Any) -> bool:
    """Serialises and writes on a worker thread; True when the file was written. Only for data nothing else changes
    meanwhile (a store loaded for this one pass)."""
    path = Path(path)

    def work() -> bool:
        text = json.dumps(data, **dumps)
        key = _key(path)
        with _lock:
            if key in _busy or key in _wanted:   # a write of the same file is under way: keep the order
                _wanted[key] = text
                return True
            _busy.add(key)
        try:
            return _write_now(path, text)
        finally:
            with _lock:
                more = key in _wanted
                if not more:
                    _busy.discard(key)
            if more:
                _drain(path)

    try:
        return await asyncio.to_thread(work)
    except OSError as exc:
        log_event("engine", "state_file_write_failed", path=path.name, error=str(exc)[:200])
        return False


async def flush() -> None:
    """Waits until every write asked for has been made (tests; a clean stop)."""
    while True:
        with _lock:
            if not _busy and not _wanted:
                return
        await asyncio.sleep(0.01)
