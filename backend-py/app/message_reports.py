"""Incoming messenger messages the owner was told about, and which of them still wait for his reaction -- kept by code
(owner's order, 2026-12-02).

    Caroline's own accounts   every message is told to the owner at once, as it arrives;
    the owner's own accounts  told only when the owner asked for it (a notification rule of his, or the reply in a
                              conversation he had her write in his name) -- app/notification_policy.py decides;
    an IMPORTANT message      (app/microagents/mail_importance.py, the owner's own rules first) that the owner has not
                              reacted to goes into every report (a recurring reminder's turn) until he reacts, with
                              the words that Caroline considers it important and is waiting for his reaction.

The ledger is one file, message_reports.json: per message {id, service, account, header, text, at, important, feedback}.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from app.logging_setup import log_event

MAX_ENTRIES = 5000
IMPORTANT_WORDS = "say that you consider it important and are therefore waiting for the owner's reaction to it"


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "message_reports.json"


def load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(data) > MAX_ENTRIES:   # the oldest go first, never one still waiting for the owner
        old = sorted((k for k, e in data.items() if not (e.get("important") and not e.get("feedback"))),
                     key=lambda k: data[k].get("at") or 0)
        for key in old[: len(data) - MAX_ENTRIES]:
            data.pop(key)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def id_of(note: str) -> str:
    return "m-" + hashlib.sha1(note.encode("utf-8")).hexdigest()[:10]


async def judge(workspace_dir: str, note: str) -> bool:
    """Whether the message of a note is important to the owner; True when it cannot be judged (nothing is dropped on
    a guess)."""
    from app import instruction_memory
    from app.microagents.mail_importance import important_numbers

    head, _, body = note.partition("\n")
    rules = [i.text for i in instruction_memory.load_instructions(workspace_dir)]
    judged = await important_numbers(rules, [{"from": head[:300], "subject": "", "preview": body[:600]}])
    return judged is None or 1 in judged


def record(workspace_dir: str, note: str, service: str, account: str, important: bool) -> str:
    """Notes a message the owner is being told about now; returns its id."""
    message_id = id_of(note)
    head, _, body = note.partition("\n")
    data = load(workspace_dir)
    data.setdefault(message_id, {"service": service, "account": account, "header": head[:300], "text": body[:500],
                                 "at": time.time(), "feedback": False})["important"] = important
    _save(workspace_dir, data)
    log_event("engine", "message_reported", id=message_id, service=service, account=account, important=important)
    return message_id


def stamp(message_id: str, important: bool) -> str:
    """What the note handed to the model says about the message, beside it."""
    if important:
        return (f"\n[Message id {message_id}. Caroline considers this message IMPORTANT: when you tell the owner about it, "
                f"{IMPORTANT_WORDS}. It will come back in every report until the owner reacts; when he does (answers, "
                "decides, says it is dealt with or not important), call message_feedback with this id.]")
    return f"\n[Message id {message_id}.]"


def awaiting(workspace_dir: str) -> list[dict[str, Any]]:
    """The important messages still waiting for the owner's reaction, oldest first."""
    rows = [{"id": k, **e} for k, e in load(workspace_dir).items() if e.get("important") and not e.get("feedback")]
    return sorted(rows, key=lambda r: r.get("at") or 0)


def report_block(workspace_dir: str) -> str:
    """The part of a report's prompt that brings back the important messages still waiting ("" when none)."""
    rows = awaiting(workspace_dir)
    if not rows:
        return ""
    lines = [f"- {r['id']} ({r.get('service') or 'messenger'}, "
             f"{'your own account' if r.get('account') == 'self' else 'the owner’s account'}, "
             f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(r.get('at') or 0))}): {r.get('header', '')}\n"
             f"  {str(r.get('text') or '').strip()[:300]}" for r in rows]
    return ("\n\nIf this reminder is a report to the owner, it includes these IMPORTANT messages, which still wait for "
            f"the owner's reaction -- every one of them, in every report, until he reacts; for each, {IMPORTANT_WORDS}. "
            "When he reacts to one, call message_feedback with its id:\n" + "\n".join(lines))


def record_feedback(workspace_dir: str, ids: list[str]) -> list[str]:
    """Marks messages as reacted to; returns the ids that were known."""
    data = load(workspace_dir)
    known = [i for i in ids if i in data]
    for i in known:
        data[i]["feedback"] = True
    if known:
        _save(workspace_dir, data)
    return known
