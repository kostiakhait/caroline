"""What of the incoming messages the user hears about, decided by code (2026-11-30).

Every new message of every messenger used to become a turn of its own, and what to leave out was left to the model.
Now the user's rules are kept here and applied before a note reaches the model:

    report  as before, but the notes of one chat that arrive close together make one turn
    digest  collected, and told in one message per window
    silent  never reaches the model (the messages stay in the messenger)

Her own accounts are answered as before; for them the policy decides only whether the user is told."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from app.logging_setup import log_event

REPORT, DIGEST, SILENT, IMPORTANT = "report", "digest", "silent", "important"
MODES = (REPORT, DIGEST, SILENT, IMPORTANT)
SERVICES = ("telegram", "whatsapp", "messenger", "facebook", "linkedin", "signal", "slack", "discord", "ratatosk", "sms")
BATCH_WINDOW_S = 60.0
DEFAULT_DIGEST_MINUTES = 30
DEFAULT_QUESTION_REMINDER_MINUTES = 120


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "notification_policy.json"


def load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return {"digest_minutes": int(data.get("digest_minutes") or DEFAULT_DIGEST_MINUTES),
                "question_reminder_minutes": int(data.get("question_reminder_minutes") or DEFAULT_QUESTION_REMINDER_MINUTES),
                "entries": list(data.get("entries") or [])}
    except (FileNotFoundError, ValueError, TypeError, AttributeError):
        return {"digest_minutes": DEFAULT_DIGEST_MINUTES, "question_reminder_minutes": DEFAULT_QUESTION_REMINDER_MINUTES,
                "entries": []}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def set_entry(workspace_dir: str, mode: str, service: str = "", account: str = "", chat: str = "", rule_id: str = "") -> None:
    """One entry per (service, account, chat): the newest replaces the older. "" means any."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    service = service.lower() if service.lower() in SERVICES else ""
    account = account if account in ("owner", "self") else ""
    data = load(workspace_dir)
    key = (service, account, chat.strip().casefold())
    data["entries"] = [e for e in data["entries"] if (e["service"], e["account"], e["chat"].casefold()) != key]
    data["entries"].append({"service": service, "account": account, "chat": chat.strip(), "mode": mode, "rule_id": rule_id, "at": time.time()})
    _save(workspace_dir, data)


def set_digest_minutes(workspace_dir: str, minutes: int) -> None:
    data = load(workspace_dir)
    data["digest_minutes"] = max(1, int(minutes))
    _save(workspace_dir, data)


def set_question_reminder_minutes(workspace_dir: str, minutes: int) -> None:
    data = load(workspace_dir)
    data["question_reminder_minutes"] = max(1, int(minutes))
    _save(workspace_dir, data)


def forget_rule(workspace_dir: str, rule_id: str) -> None:
    """The user withdrew a rule: what it set goes with it."""
    data = load(workspace_dir)
    kept = [e for e in data["entries"] if not rule_id or e.get("rule_id") != rule_id]
    if len(kept) != len(data["entries"]):
        data["entries"] = kept
        _save(workspace_dir, data)


def header_of(note: str) -> str:
    return note.split("\n", 1)[0]


def describe(note: str, service: str = "") -> tuple[str, str]:
    """(service, "owner" or "self") of a channel's note."""
    head = header_of(note).lower()
    if not service:
        service = next((s for s in ("messenger", "whatsapp", "telegram", "signal", "slack", "discord", "ratatosk",
                                    "linkedin", "facebook", "sms") if s in head), "")
    own = 'account="self"' in note or "Caroline's own separate" in note or "separate Discord bot account" in note
    return service, "self" if own else "owner"


def mode_for(workspace_dir: str, note: str, service: str, account: str) -> str:
    """The most specific entry that matches; between equals, the newest."""
    head = header_of(note).casefold()
    best: tuple[tuple[bool, bool, bool, float], str] | None = None
    for e in load(workspace_dir)["entries"]:
        if e["service"] and e["service"] != service:
            continue
        if e["account"] and e["account"] != account:
            continue
        if e["chat"] and e["chat"].casefold() not in head:
            continue
        rank = (bool(e["chat"]), bool(e["service"]), bool(e["account"]), float(e.get("at") or 0))
        if best is None or rank > best[0]:
            best = (rank, e["mode"])
    return best[1] if best else REPORT


def chat_key(note: str, service: str, account: str) -> str:
    return f"{service}/{account}/" + re.sub(r"message_id=\d+|message \d+", "", header_of(note))


class Batcher:
    """Collects notes and hands each batch on once, `window_s` after its first note."""

    def __init__(self) -> None:
        self._batches: dict[str, list[str]] = {}
        self._tasks: set[asyncio.Task] = set()

    def add(self, key: str, note: str, window_s: float, deliver: Callable[[list[str]], None]) -> None:
        batch = self._batches.get(key)
        if batch is not None:
            batch.append(note)
            return
        self._batches[key] = [note]

        async def flush() -> None:
            await asyncio.sleep(window_s)
            notes = self._batches.pop(key, [])
            if notes:
                deliver(notes)

        task = asyncio.ensure_future(flush())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


_batcher = Batcher()

DIGEST_HEAD = (
    "[A digest of messages that arrived since the last one. Tell the user in ONE short message who wrote, in which "
    "messenger, and whether anything waits for the user's answer; do not retell the messages one by one.]"
)

# What every note about a new message in the OWNER's own account says (2026-12-01, owner: "не комментировать без спросу
# мессенджеры владельца"): who wrote and what about, at most -- no comment, no analysis, no offer. One text for every
# channel.
OWNER_CORRESPONDENCE_RULE = (
    "This is the OWNER'S OWN correspondence, not yours. If it is worth telling at all, say in one or two lines who "
    "wrote and what about -- no comments, no interpretation, no reading of its files or logs, and no offer or question "
    "about what to do with it; act on it only when the owner asks. It is a matter of its own: nothing of it belongs to "
    "any task the owner gave you. Do not reply as the owner unless they have explicitly asked you to send this specific "
    "reply"
)

SILENT_REPORT = "\n\nThe user does not want to hear about this: after handling it reply with exactly [[NO_UPDATE]]."


async def _route_by_importance(workspace_dir: str, note: str, deliver: Callable[[str], None]) -> None:
    """Mode "important": what the owner's own rules (and the default meaning of important) call important is told as it
    comes; the rest is collected into the digest. When it cannot be judged it is told."""
    from app import instruction_memory
    from app.microagents.mail_importance import important_numbers

    head, _, body = note.partition("\n")
    rules = [i.text for i in instruction_memory.load_instructions(workspace_dir)]
    judged = await important_numbers(rules, [{"from": head[:200], "subject": "", "preview": body[:300]}])
    if judged is None or 1 in judged:
        _batcher.add(chat_key(note, *describe(note)), note, BATCH_WINDOW_S, lambda notes: deliver("\n\n".join(notes)))
        return
    window = load(workspace_dir)["digest_minutes"] * 60
    _batcher.add("digest", note, window, lambda notes: deliver(DIGEST_HEAD + "\n\n" + "\n\n".join(notes)))


def route(workspace_dir: str, note: str, deliver: Callable[[str], None], answer_own: Callable[[str], None], service: str = "") -> None:
    """The one gate of every incoming-message note. Notes that are not about a new message (a lost session, an
    error) always pass."""
    if not note.startswith("[New "):
        deliver(note)
        return
    service, account = describe(note, service)
    mode = mode_for(workspace_dir, note, service, account)
    if account == "self":
        answer_own(note if mode == REPORT else note + SILENT_REPORT)
        return
    if mode == SILENT:
        log_event("engine", "notification_silent", service=service, account=account)
        return
    if mode == IMPORTANT:
        asyncio.ensure_future(_route_by_importance(workspace_dir, note, deliver))
        return
    if mode == DIGEST:
        window = load(workspace_dir)["digest_minutes"] * 60
        _batcher.add("digest", note, window, lambda notes: deliver(DIGEST_HEAD + "\n\n" + "\n\n".join(notes)))
        return
    _batcher.add(chat_key(note, service, account), note, BATCH_WINDOW_S, lambda notes: deliver("\n\n".join(notes)))
