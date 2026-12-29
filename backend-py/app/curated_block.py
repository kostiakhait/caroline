"""A block of the system prompt that a microagent assembles from a store that is never cut.

Owner's order 2026-12-29: no quantitative limit may cut or push out what Caroline keeps. The stores (working memory, topic
memory) hold everything; what goes into the prompt is chosen by a microagent that sees the whole store. A microagent takes
seconds and the prompt is built at once, so the chosen block is kept here, keyed by what it was chosen from: the prompt
reads the block of the store as it is now, or else the last one chosen, and a new choice is started in the background.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.logging_setup import log_event

_running: set[tuple[str, str]] = set()


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _path(state_dir: str, name: str) -> Path:
    return Path(state_dir) / f"curated-{name}.json"


def load(state_dir: str, name: str) -> dict[str, Any] | None:
    """{"key", "value", "at"} of the last choice, or None."""
    try:
        data = json.loads(_path(state_dir, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and "key" in data and "value" in data else None


def store(state_dir: str, name: str, key: str, value: Any) -> None:
    path = _path(state_dir, name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"key": key, "value": value, "at": time.time()}, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log_event("engine", "curated_block_store_failed", name=name, error=str(exc)[:200])


def current(state_dir: str, name: str, key: str) -> tuple[Any, bool]:
    """(the value chosen, whether it was chosen from exactly this key). (None, False) while nothing was ever chosen."""
    saved = load(state_dir, name)
    if saved is None:
        return None, False
    return saved["value"], saved["key"] == key


def refresh_in_background(state_dir: str, name: str, key: str, choose: Callable[[], Awaitable[Any]]) -> None:
    """Starts `choose()` (a microagent run) once per (name, key) and keeps its result. Does nothing outside a running event
    loop (a test, a script) and while the same choice is already under way. A failed run keeps the old block."""
    mark = (name, key)
    if mark in _running:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _running.add(mark)

    async def run() -> None:
        try:
            value = await choose()
            if value is not None:
                store(state_dir, name, key, value)
                log_event("engine", "curated_block_chosen", name=name)
        except Exception as exc:  # noqa: BLE001 -- the prompt goes on with the last block
            log_event("engine", "curated_block_failed", name=name, error=f"{type(exc).__name__}: {exc}"[:300])
        finally:
            _running.discard(mark)

    loop.create_task(run())
