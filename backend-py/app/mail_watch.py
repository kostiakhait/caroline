"""The mail watch: important mail is told as it arrives (owner's order, 2026-12-02).

Nothing read the mailboxes unless a report the owner had set up asked for it: with no such report, no letter was ever
seen, and with one every two hours an urgent letter waited for it. Now every mailbox the setup gave a role (the
owner's and Caroline's, wizard.json emailRoles) with credentials kept on this machine is read every few minutes. A new
letter that is important (app/mail_reports.py, the owner's own rules first) is told to the owner at once, with the
words that Caroline considers it important and waits for his reaction, and noted as reported: from then on it comes
back in every report until he reacts. Anything else is not told (the reports skip it too).

The first reading of a mailbox only records where it stands. State: mail_watch.json (the newest uid seen per mailbox)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable

from app.logging_setup import log_event

FIRST_LIST = 30   # the very first reading only records where the mailbox stands
FOLDER = "INBOX"


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "mail_watch.json"


def _load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def mailboxes(workspace_dir: str) -> list[tuple[str, str, dict[str, Any]]]:
    """(address, role, credentials) of every mailbox with a role and credentials kept on this machine."""
    from app import send_identity
    from app.plugins import email_credentials

    out = []
    for address, role in send_identity.email_roles(workspace_dir).items():
        creds = email_credentials.load_local(address)
        if role in ("owner", "caroline") and email_credentials.complete(creds):
            out.append((address, role, {**creds, "address": address}))
    return out


def note_for(address: str, role: str, letter: dict[str, Any]) -> str:
    from app.untrusted_text import third_party_label, third_party_text

    sender = third_party_label(str(letter.get("from") or ""))
    whose = "the owner's mailbox" if role == "owner" else "your own mailbox"
    preview = str(letter.get("preview") or letter.get("snippet") or "")[:400]
    return (
        f"[New IMPORTANT letter in {whose} {address} (folder {FOLDER}, uid {letter.get('uid')}), from {sender}, "
        f"subject \"{third_party_label(str(letter.get('subject') or ''))}\", {letter.get('date') or ''}:\n"
        f"{third_party_text(preview, sender) if preview else '(read it with email_get_message)'}\n"
        "Caroline considers this letter important: tell the owner now, in one short message -- who wrote, what about, "
        "what it asks of him and by when -- and say that you consider it important and are waiting for his reaction. "
        "It comes back in every report until he reacts; when he does, call email_feedback for it.]"
    )


async def tick(workspace_dir: str, deliver: Callable[[str], None], list_messages: Any = None,
               latest_uid: Any = None, calendar_parts: Any = None) -> None:
    """One reading of every mailbox: a cheap look at its newest uid, and the list only when something came."""
    from app import mail_reports

    if list_messages is None:
        from app.plugins.email_plugin import email_list_messages as list_messages
    if latest_uid is None:
        from app.plugins.email_plugin import email_latest_uid as latest_uid
    if calendar_parts is None:
        from app.plugins.email_plugin import email_calendar_parts as calendar_parts
    state = _load(workspace_dir)
    for address, role, creds in mailboxes(workspace_dir):
        last = state.get(address)
        if not creds.get("imapHost"):
            await _read_pop3(workspace_dir, state, address, role, creds, deliver, list_messages, calendar_parts)
            continue
        try:
            extra = {"creds": creds} if creds.get("imapPort") not in (None, 993) or creds.get("user") or creds.get("imapSecurity") else {}
            newest = await latest_uid(address, creds["password"], creds["imapHost"], FOLDER, **extra)
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "mail_watch_read_failed", address=address, error=f"{type(exc).__name__}: {exc}"[:200])
            continue
        if last is not None and newest is not None and int(newest) <= int(last):
            continue
        # Uids only grow: everything since the last reading is in the newest (newest - last) letters, so none is left out.
        limit = FIRST_LIST if last is None or newest is None else max(FIRST_LIST, int(newest) - int(last))
        try:
            reply = await list_messages({**creds, "folder": FOLDER, "limit": limit}, None)
            letters = [m for m in json.loads(reply["text"]) if isinstance(m, dict) and not m.get("awaitingReaction")]
        except Exception as exc:  # noqa: BLE001 -- one mailbox's trouble never stops the others
            log_event("engine", "mail_watch_read_failed", address=address, error=f"{type(exc).__name__}: {exc}"[:200])
            continue
        uids = [int(m["uid"]) for m in letters if str(m.get("uid", "")).isdigit()]
        if not uids:
            continue
        state[address] = max([*uids, int(last or 0)])
        if last is None:
            log_event("engine", "mail_watch_initialized", address=address, newest_uid=state[address])
            continue
        fresh = [m for m in letters if str(m.get("uid", "")).isdigit() and int(m["uid"]) > int(last)]
        await _tell(workspace_dir, address, role, creds, sorted(fresh, key=lambda m: int(m["uid"])), deliver, calendar_parts)
    _save(workspace_dir, state)


async def _read_pop3(workspace_dir: str, state: dict[str, Any], address: str, role: str, creds: dict[str, Any],
                     deliver: Callable[[str], None], list_messages: Any, calendar_parts: Any) -> None:
    """A POP3 mailbox: its letters are named by strings in no order, so the names already seen are kept."""
    try:
        reply = await list_messages({**creds, "folder": FOLDER, "limit": FIRST_LIST}, None)
        letters = [m for m in json.loads(reply["text"]) if isinstance(m, dict) and not m.get("awaitingReaction")]
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "mail_watch_read_failed", address=address, error=f"{type(exc).__name__}: {exc}"[:200])
        return
    seen = state.get(address) if isinstance(state.get(address), list) else None
    names = [str(m.get("uid")) for m in letters]
    state[address] = [*names, *[u for u in seen or [] if u not in names]][:500]
    if seen is None:
        log_event("engine", "mail_watch_initialized", address=address, newest_uid=len(names))
        return
    fresh = [m for m in letters if str(m.get("uid")) not in seen]
    await _tell(workspace_dir, address, role, creds, fresh[::-1], deliver, calendar_parts)


async def _tell(workspace_dir: str, address: str, role: str, creds: dict[str, Any], fresh: list[dict[str, Any]],
                deliver: Callable[[str], None], calendar_parts: Any) -> None:
    from app import mail_reports

    if role == "owner":   # invitations and answers reach his calendar whether or not the letter is important
        for letter in fresh:
            try:
                uid = str(letter["uid"])
                await calendar_parts({**creds, "folder": FOLDER, "uid": int(uid) if uid.isdigit() else uid}, None)
            except Exception as exc:  # noqa: BLE001
                log_event("engine", "mail_watch_calendar_failed", address=address, error=f"{type(exc).__name__}: {exc}"[:200])
    told = [m for m in fresh if m.get("important") and m.get("reportCode") == "new"]
    for letter in told:
        deliver(note_for(address, role, letter))
    if told:
        mail_reports.record_reported(workspace_dir, address, FOLDER, [{"uid": m["uid"]} for m in told])
        log_event("engine", "mail_watch_told", address=address, count=len(told))


def start_mail_watch(workspace_dir: str, deliver: Callable[[str], None],
                     ready: Callable[[], bool] = lambda: True) -> "asyncio.Task[None]":
    """`ready()` says whether there is someone to tell now: until then nothing is read."""
    from app.task_supervisor import supervise

    async def _loop() -> None:
        while True:
            if not ready():
                await asyncio.sleep(10.0)
                continue
            try:
                await tick(workspace_dir, deliver)
            except Exception as exc:  # noqa: BLE001 -- a bad reading never kills the watch
                log_event("engine", "mail_watch_tick_failed", error=f"{type(exc).__name__}: {exc}"[:200])
            from app import owner_settings
            await asyncio.sleep(float(owner_settings.get(workspace_dir, "mail.check_every_minutes")) * 60)

    return supervise("mail_watch", _loop)
