"""Where each chat of a live-event channel stood when it was last handled, and when the channel was last connected
(2026-12-02): what lets Slack and Discord read, on reconnect, the messages that came while Caroline was away. Their
connections deliver only live events; anything sent while she was off, restarting or offline was lost.

One file, channel_seen.json: {"<service>:<account>": {"aliveAt": epoch seconds, "chats": {chat id: newest marker}}}.
A marker is what the service orders messages by (Slack's ts, Discord's snowflake id), kept as a string and compared
exactly as a decimal (a 64-bit snowflake does not fit a float)."""

from __future__ import annotations

import json
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.logging_setup import log_event

SAVE_EVERY_S = 30.0


def _num(marker: Any) -> Decimal:
    try:
        return Decimal(str(marker)) if marker not in (None, "") else Decimal(0)
    except InvalidOperation:
        return Decimal(0)


class SeenStore:
    def __init__(self, path: Path | None = None) -> None:
        self._path_override = path
        self._data: dict[str, Any] | None = None
        self._saved_at = 0.0

    def _path(self) -> Path:
        if self._path_override is not None:
            return self._path_override
        from app.workspace_dir import WORKSPACE_DIR
        return Path(WORKSPACE_DIR) / "channel_seen.json"

    def _load(self) -> dict[str, Any]:
        if self._data is None:
            try:
                data = json.loads(self._path().read_text(encoding="utf-8"))
                self._data = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def save(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._saved_at < SAVE_EVERY_S:
            return
        self._saved_at = now
        try:
            path = self._path()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._load()), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            log_event("engine", "channel_seen_save_failed", error=str(exc)[:200])

    def _of(self, key: str) -> dict[str, Any]:
        return self._load().setdefault(key, {"aliveAt": None, "chats": {}})

    def last(self, key: str, chat: Any) -> Decimal:
        return _num(self._of(key)["chats"].get(str(chat)))

    def chats(self, key: str) -> list[str]:
        return list(self._of(key)["chats"])

    def note(self, key: str, chat: Any, marker: Any) -> None:
        chats = self._of(key)["chats"]
        if _num(marker) > _num(chats.get(str(chat))):
            chats[str(chat)] = str(marker)
            self.save()

    def alive_at(self, key: str) -> float | None:
        return self._of(key).get("aliveAt")

    def alive(self, key: str, force: bool = False) -> None:
        self._of(key)["aliveAt"] = time.time()
        self.save(force)


seen = SeenStore()
