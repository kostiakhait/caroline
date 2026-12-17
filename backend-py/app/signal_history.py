"""What Caroline's Signal accounts have received, kept so it can be searched and read later (2026-11-30).

signal-cli keeps no message history of its own, so a message that was not read the moment it came could never be found
again. Every received text is appended here (one JSON line per message, per account) by the channel's receive handler;
search and reading go over this file. Only what arrived while the channel was running is in it."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR

MAX_FILE_BYTES = 20_000_000


def _path(account: str) -> Path:
    return Path(WORKSPACE_DIR) / "signal_history" / f"{account}.jsonl"


def record(account: str, chat: str, chat_name: str, sender: str, text: str) -> None:
    """Never raises: the history is a convenience, not part of receiving."""
    if not (text or "").strip():
        return
    try:
        path = _path(account)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_FILE_BYTES:
            lines = path.read_text(encoding="utf-8").splitlines()
            path.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
        entry = {"ms": int(time.time() * 1000), "chat": chat, "chatName": chat_name, "from": sender, "text": text}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001
        log_event("plugin:signal", "history_record_failed", error=str(exc)[:200])


def _entries(account: str) -> list[dict[str, Any]]:
    try:
        raw = _path(account).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out = []
    for line in raw.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def search(account: str, query: str, limit: int = 20) -> list[dict[str, Any]]:
    needle = query.strip().lower()
    hits = [e for e in _entries(account) if needle in (e.get("text") or "").lower() or needle in (e.get("chatName") or "").lower()]
    return hits[-limit:][::-1]


def read(account: str, chat: str, limit: int = 50) -> list[dict[str, Any]]:
    """The latest stored messages of one chat (a group id, a number, or the chat's name), oldest first."""
    key = chat.strip().lower()
    rows = [e for e in _entries(account) if key in (str(e.get("chat")).lower(), str(e.get("chatName")).lower())]
    return rows[-limit:]
