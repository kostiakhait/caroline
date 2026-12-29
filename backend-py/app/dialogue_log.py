"""The exact record of the dialogue with the user, as it happened on the screen (2026-10-26, explicit instruction).

The CLI's own transcript is what the MODEL said; between that and the window there are filters (reply review, translation,
silence rules), so it is not what the user was SHOWN. This log holds what really crossed: every message the user sent, every
message that reached the window (after the filters, in the form the user read it), and -- marked as withheld -- what the
model said that a filter kept back. The model reads it through the get_dialogue_transcript tool (plugins/dialogue_plugin.py).

One JSON line per entry in <workspace>/dialogue-log-<tab>.jsonl; appended in the order things happened; never rewritten."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.logging_setup import log_event

USER, ASSISTANT, META = "user", "assistant", "meta"
SHOWN, NOTE, REPORT, WITHHELD = "shown", "progress_note", "report", "withheld"
MATTER = "matter"   # a META entry: which matter (track) an earlier user message turned out to belong to

# Every entry may carry the matter (track) it belongs to (2026-12-01, owner: "в реплики каролины может попадать все, что
# угодно, но она должна четко понимать, что к какой задаче относится"): "track" is the key of the matter (a memory
# track id, "new:<words>" for a matter no track covers yet, "incoming:<channel>/<chat>" for a report on an incoming
# message, "internal:<what>" for a reminder or other note), "matter" its words. Assistant entries get it when they
# are written; a user message gets it a moment later, when the router has decided, as a META entry pointing at it.

READ_TAIL_BYTES = 3_000_000
DEFAULT_LIMIT = 30
MAX_LIMIT = 200
# The owner's dialogue a background turn is shown: the last day (main.py's reminder firing, app/matters.py).
OWNER_DIALOGUE_WINDOW_MINUTES = 24 * 60
MAX_OUTPUT_CHARS = 24_000


def log_path(workspace_dir: str, tab_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", tab_id or "1")
    return Path(workspace_dir) / f"dialogue-log-{safe}.jsonl"


def append(workspace_dir: str, tab_id: str, role: str, text: str, kind: str = SHOWN, **meta: Any) -> int | None:
    """Never raises: the log is a record, not part of the dialogue's own path. Returns the entry's ms (its key for
    tag_matter), None when nothing was written."""
    if not (text or "").strip():
        return None
    if role == ASSISTANT and "track" not in meta:
        track, matter = _current.get(tab_id or "1") or ("", "")
        meta = {**meta, "track": track, "matter": matter}
    ms = _write(workspace_dir, tab_id, {"role": role, "kind": kind, "text": text, **{k: v for k, v in meta.items() if v}})
    if role == USER and ms and "track" not in meta:
        _untagged_user_ms.setdefault(tab_id or "1", []).append(ms)
    return ms


# The matter of the turn in progress per tab: what Caroline says now is filed under it. A real message of the owner
# clears it until the router has decided; a report or a reminder sets its own (app/turn_matter.py).
_current: dict[str, tuple[str, str]] = {}
# The owner's messages of this process that no matter has been given to yet (they go to the next routed matter).
_untagged_user_ms: dict[str, list[int]] = {}


def set_current_matter(tab_id: str, track: str = "", matter: str = "") -> None:
    _current[tab_id or "1"] = (track, matter)


def current_matter(tab_id: str) -> tuple[str, str]:
    return _current.get(tab_id or "1") or ("", "")


def tag_new_user_messages(workspace_dir: str, tab_id: str, track: str, matter: str) -> None:
    """The router decided: the owner's messages written since the last decision belong to `track`, and so does what
    Caroline says from now on in this turn."""
    for ms in _untagged_user_ms.pop(tab_id or "1", []):
        tag_matter(workspace_dir, tab_id, ms, track, matter)
    set_current_matter(tab_id, track, matter)


_last_ms = 0


def _write(workspace_dir: str, tab_id: str, fields: dict[str, Any]) -> int | None:
    global _last_ms
    try:
        now = time.time()
        ms = max(int(now * 1000), _last_ms + 1)   # unique: a META entry finds its message by it
        _last_ms = ms
        entry = {"ts": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds"), "ms": ms, **fields}
        with open(log_path(workspace_dir, tab_id), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return ms
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "dialogue_log_append_failed", tab_id=tab_id, error=str(exc)[:200])
        return None


def tag_matter(workspace_dir: str, tab_id: str, for_ms: int | None, track: str, matter: str) -> None:
    """Records which matter the message written at `for_ms` belongs to (the log is never rewritten)."""
    if for_ms and track:
        _write(workspace_dir, tab_id, {"role": META, "kind": MATTER, "for_ms": for_ms, "track": track, "matter": matter})


def read_entries(workspace_dir: str, tab_id: str) -> list[dict[str, Any]]:
    path = log_path(workspace_dir, tab_id)
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > READ_TAIL_BYTES:
                f.seek(size - READ_TAIL_BYTES)
                f.readline()  # a cut line
            raw = f.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return []
    entries = []
    matters: dict[int, dict[str, Any]] = {}
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("role") == META:
            if entry.get("kind") == MATTER and entry.get("for_ms"):
                matters[int(entry["for_ms"])] = entry
            continue
        if entry.get("text"):
            entries.append(entry)
    for entry in entries:
        tag = matters.get(int(entry.get("ms") or 0))
        if tag:
            entry["track"], entry["matter"] = tag.get("track"), tag.get("matter")
    return entries


def shown_texts(workspace_dir: str, tab_id: str, within_s: float) -> list[str]:
    """What the assistant showed the user (answers and reports) in the last `within_s` seconds, oldest first."""
    cutoff = (time.time() - within_s) * 1000
    return [e["text"] for e in read_entries(workspace_dir, tab_id)
            if e.get("role") == ASSISTANT and e.get("kind") in (SHOWN, REPORT) and e.get("ms", 0) >= cutoff]


def is_incoming(entry: dict[str, Any]) -> bool:
    return str(entry.get("track") or "").startswith(("incoming:", "internal:"))


def line_of(entry: dict[str, Any], chars: int = 600) -> str:
    """One entry as a line for a model that judges the dialogue: who said it and which matter it belongs to."""
    text = str(entry.get("text") or "").strip().replace("\n", " ")
    return f"{_label(entry)}: {text[:chars]}"


def recent_lines(workspace_dir: str, tab_id: str, limit: int, chars: int = 600) -> list[str]:
    """The last `limit` messages the user sent or was shown, each with its matter; oldest first."""
    shown = [e for e in read_entries(workspace_dir, tab_id)
             if e.get("role") == USER or e.get("kind") in (SHOWN, REPORT)]
    return [line_of(e, chars) for e in shown[-limit:]]


def owner_messages_of(workspace_dir: str, tab_id: str, track: str, limit: int = 8) -> list[dict[str, Any]]:
    """The user's own messages that belong to the matter `track`, oldest first."""
    if not track:
        return []
    own = [e for e in read_entries(workspace_dir, tab_id) if e.get("role") == USER and e.get("track") == track]
    return own[-limit:]


def _matter_label(entry: dict[str, Any]) -> str:
    matter = str(entry.get("matter") or "").strip()
    if not matter:
        return ""
    if str(entry.get("track") or "").startswith("incoming:"):
        return f" [matter: {matter} -- a report on an incoming message, not a request of the user]"
    if str(entry.get("track") or "").startswith("internal:"):
        return f" [matter: {matter} -- Caroline's own background work, not a request of the user]"
    return f" [matter: {matter}]"


def _label(entry: dict[str, Any]) -> str:
    if entry.get("role") == USER:
        return "User" + (" (voice)" if entry.get("voice") else "") + _matter_label(entry)
    kind = entry.get("kind")
    if kind == WITHHELD:
        return "Caroline [WITHHELD -- said by the model, NOT shown to the user]" + _matter_label(entry)
    if kind == NOTE:
        return "Caroline [progress note]" + _matter_label(entry)
    if kind == REPORT:
        return "Caroline [report added by the delivery check]" + _matter_label(entry)
    return "Caroline" + _matter_label(entry)


def select(entries: list[dict[str, Any]], limit: int = DEFAULT_LIMIT, since_minutes: float | None = None,
           contains: str | None = None, include_withheld: bool = True) -> list[dict[str, Any]]:
    picked = entries
    if not include_withheld:
        picked = [e for e in picked if e.get("kind") != WITHHELD]
    if since_minutes is not None and since_minutes > 0:
        cutoff = (time.time() - since_minutes * 60) * 1000
        picked = [e for e in picked if e.get("ms", 0) >= cutoff]
    if contains and contains.strip():
        needle = contains.strip().lower()
        picked = [e for e in picked if needle in str(e.get("text", "")).lower()]
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    return picked[-limit:]


def render(entries: list[dict[str, Any]]) -> str:
    """Whole messages, oldest first; when the total is too long the OLDEST are left out and the text says so."""
    blocks = [f"[{e.get('ts', '?')}] {_label(e)}:\n{e['text']}" for e in entries]
    out, total, skipped = [], 0, 0
    for block in reversed(blocks):
        if total + len(block) > MAX_OUTPUT_CHARS and out:
            skipped += 1
            continue
        out.append(block)
        total += len(block)
    out.reverse()
    head = f"(the {skipped} oldest of the selected messages are left out for length; ask with a smaller limit or contains)\n\n" if skipped else ""
    return head + "\n\n".join(out) if out else "(no messages match)"


RECENT_WINDOW_S = 30 * 60


def recent_exchange(workspace_dir: str, within_s: float = RECENT_WINDOW_S, chars: int = 300, limit: int = 12) -> list[str]:
    """What the owner wrote and what was shown to him in the last `within_s` seconds, on any tab, oldest first (lines
    for a model that judges whether a new letter merely confirms what the owner has just done)."""
    cutoff = (time.time() - within_s) * 1000
    entries: list[dict[str, Any]] = []
    try:
        paths = list(Path(workspace_dir).glob("dialogue-log-*.jsonl"))
    except OSError:
        return []
    for path in paths:
        tab = path.stem[len("dialogue-log-"):]
        entries.extend(e for e in read_entries(workspace_dir, tab)
                       if e.get("ms", 0) >= cutoff and (e.get("role") == USER or e.get("kind") in (SHOWN, REPORT)))
    entries.sort(key=lambda e: e.get("ms", 0))
    return [line_of(e, chars) for e in entries[-limit:]]
