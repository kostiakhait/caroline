"""What Caroline has told the owner about each letter, kept by code (2026-11-30).

The unread flag used to decide what is reported: mail read anywhere else (on the phone, by the owner) was never
reported, and what she had reported stayed unread and was reported again. The flag says nothing about that. Now:

  * a letter she has not reported is reported, whoever marked it read;
  * an IMPORTANT letter (judged by app/microagents/mail_importance.py, with the owner's own rules) is marked read only
    once the owner has reacted to it; until then it is reported again, at most once per interval, for a day after the
    first report;
  * any other letter is reported once and marked read.

The ledger is one file, mail_reports.json: per letter {important, reports, first_at, last_at, feedback}."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from app import notification_policy
from app.logging_setup import log_event

REPEAT_WINDOW_S = 24 * 3600


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "mail_reports.json"


def load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(data) > 20000:   # the oldest letters go first
        for key in sorted(data, key=lambda k: data[k].get("last_at") or 0)[:5000]:
            data.pop(key)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def key_of(address: str, folder: str, message: dict[str, Any]) -> str:
    return f"{address.lower()}|{folder}|{message.get('uid')}"


def status_of(entry: dict[str, Any] | None, important: bool, now: float, repeat_s: float) -> tuple[str, str]:
    """(code, words for the model). code: new | repeat | done."""
    if not entry or not entry.get("reports"):
        return "new", "NOT reported to the owner yet: report it now, whether it is marked read or not"
    if entry.get("important") or important:
        if entry.get("feedback"):
            return "done", "important; the owner has reacted: do not report it again"
        age = now - (entry.get("first_at") or now)
        if age >= REPEAT_WINDOW_S:
            return "done", "important and unanswered, but the day of reminders is over: do not report it again"
        if now - (entry.get("last_at") or 0) >= repeat_s:
            return "repeat", "IMPORTANT, the owner has not reacted yet: remind them of it"
        return "done", "important; it was reported a moment ago: do not report it again yet"
    return "done", "already reported: do not report it again"


async def annotate(workspace_dir: str, address: str, folder: str, messages: list[dict[str, Any]]) -> None:
    """Adds `report` (what to do with the letter) and `important` to every message of a list, and remembers the
    importance judged for letters not seen here before."""
    from app import instruction_memory
    from app.microagents.mail_importance import important_numbers

    ledger = load(workspace_dir)
    now = time.time()
    repeat_s = notification_policy.load(workspace_dir)["question_reminder_minutes"] * 60
    fresh = [(i, m) for i, m in enumerate(messages) if isinstance(m, dict) and "important" not in (ledger.get(key_of(address, folder, m)) or {})]
    judged: set[int] | None = None
    if fresh:
        rules = [i.text for i in instruction_memory.load_instructions(workspace_dir)]
        judged = await important_numbers(rules, [
            {"from": str(m.get("from") or ""), "subject": str(m.get("subject") or ""),
             "preview": str(m.get("preview") or m.get("snippet") or m.get("text") or "")} for _i, m in fresh])
    changed = False
    for n, (i, m) in enumerate(fresh, 1):
        entry = ledger.setdefault(key_of(address, folder, m), {"reports": 0, "last_at": now})
        # When it cannot be judged the letter counts as important: nothing is marked read on a guess.
        entry["important"] = True if judged is None else n in judged
        changed = True
    if changed:
        _save(workspace_dir, ledger)
    for m in messages:
        if not isinstance(m, dict):
            continue
        entry = ledger.get(key_of(address, folder, m))
        code, words = status_of(entry, bool(entry and entry.get("important")), now, repeat_s)
        m["important"] = bool(entry and entry.get("important"))
        m["report"] = words
        m["reportCode"] = code


def record_reported(workspace_dir: str, address: str, folder: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Notes that the letters were reported; returns the ones that are not important (to be marked read)."""
    ledger = load(workspace_dir)
    now = time.time()
    to_mark = []
    for m in messages:
        entry = ledger.setdefault(key_of(address, folder, m), {"important": True})
        entry["reports"] = int(entry.get("reports") or 0) + 1
        entry["first_at"] = entry.get("first_at") or now
        entry["last_at"] = now
        if not entry.get("important"):
            to_mark.append(m)
    _save(workspace_dir, ledger)
    log_event("plugin:email", "mail_reported", count=len(messages), to_mark=len(to_mark))
    return to_mark


def record_feedback(workspace_dir: str, address: str, folder: str, messages: list[dict[str, Any]]) -> None:
    ledger = load(workspace_dir)
    for m in messages:
        entry = ledger.setdefault(key_of(address, folder, m), {"important": True})
        entry["feedback"] = True
        entry["last_at"] = time.time()
    _save(workspace_dir, ledger)


def blocks_read_mark(workspace_dir: str, address: str, folder: str, uid: Any) -> str:
    """Why the letter may not be marked read now ("" when it may): an important letter waits for the owner's reaction."""
    for key, entry in load(workspace_dir).items():
        if key.startswith(f"{address.lower()}|{folder}|") and key.endswith(f"|{uid}") and entry.get("important") and not entry.get("feedback") and entry.get("reports"):
            return ("This letter is important and the owner has not reacted to it yet, so it stays unread. When the owner "
                    "answers, decides or says it is dealt with, call email_feedback; it marks the letter read.")
    return ""
