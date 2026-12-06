"""What of the incoming messages the user hears about, decided by code (2026-11-30).

Every new message of every messenger used to become a turn of its own, and what to leave out was left to the model.
Now the user's rules are kept here and applied before a note reaches the model (route):

    report     the notes of one chat that arrive close together make one turn
    digest     collected, and told in one message per window
    important  the important ones told as they come, the rest in the digest
    silent     never reaches the model (the messages stay in the messenger)

Owner's order 2026-12-02: messages in HER OWN accounts are always told to the owner at once (and answered); messages
in the OWNER's own accounts are told only when he asked for it -- by a mode he set, or as the answer in a conversation
she held in his name at his request. An important message he has not reacted to comes back in every report
(app/message_reports.py)."""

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
    """The most specific entry that matches; between equals, the newest. REPORT when none does."""
    return asked_mode(workspace_dir, note, service, account) or REPORT


def asked_mode(workspace_dir: str, note: str, service: str, account: str) -> str | None:
    """The mode of the most specific entry the owner set that matches (between equals, the newest); None when he set
    none for this."""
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
    return best[1] if best else None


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


async def _tell(workspace_dir: str, note: str, service: str, account: str, mode: str,
                deliver: Callable[[str], None], answer_own: Callable[[str], None]) -> None:
    """A message the owner is told about: its importance is judged (the owner's own rules first), it is noted in the
    ledger of app/message_reports.py -- an important one comes back in every report until he reacts -- and the note
    carries its id and, when important, the words to say. Then it goes its way: her own account's to the session that
    answers it (and tells the owner at once), the owner's by his mode -- "important" tells the important ones as they
    come and gathers the rest into the digest."""
    from app import message_reports

    try:
        important = await message_reports.judge(workspace_dir, note)
        note += message_reports.stamp(message_reports.record(workspace_dir, note, service, account, important), important)
    except Exception as exc:  # noqa: BLE001 -- the message is told all the same
        important = True
        log_event("engine", "message_report_failed", service=service, error=str(exc)[:200])
    if account == "self":
        answer_own(note)
        return
    if mode == DIGEST or (mode == IMPORTANT and not important):
        window = load(workspace_dir)["digest_minutes"] * 60
        _batcher.add("digest", note, window, lambda notes: deliver(DIGEST_HEAD + "\n\n" + "\n\n".join(notes)))
        return
    from app import owner_settings   # the owner's setting; BATCH_WINDOW_S is its default
    window = float(owner_settings.get(workspace_dir, "notifications.group_seconds"))
    _batcher.add(chat_key(note, service, account), note, window, lambda notes: deliver("\n\n".join(notes)))


def route(workspace_dir: str, note: str, deliver: Callable[[str], None], answer_own: Callable[[str], None], service: str = "") -> None:
    """The one gate of every incoming-message note (owner's order, 2026-12-02). Notes that are not about a new message
    (a lost session, an error) always pass.

      * her own accounts: every message is told to the owner at once, whatever mode is set;
      * the owner's own accounts: told only when he asked for it -- a mode he set that matches (report, digest,
        important; silent keeps it away), or the answer in a conversation she held in his name at his request
        (app/action_ledger.owner_conversation_with); anything else never reaches the model."""
    if not note.startswith("[New "):
        deliver(note)
        return
    service, account = describe(note, service)
    if account == "self":
        asyncio.ensure_future(_tell(workspace_dir, note, service, account, REPORT, deliver, answer_own))
        return
    mode = asked_mode(workspace_dir, note, service, account)
    if mode is None:
        from app import action_ledger

        if not action_ledger.owner_conversation_with(workspace_dir, header_of(note)):
            log_event("engine", "notification_owner_unasked", service=service)
            return
        mode = REPORT
    if mode == SILENT:
        log_event("engine", "notification_silent", service=service, account=account)
        return
    asyncio.ensure_future(_tell(workspace_dir, note, service, account, mode, deliver, answer_own))
