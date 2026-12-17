"""The rest of RoCat's mail page: the source of a letter, import and export of mailboxes, calendar invitations, rules,
spam, snoozed letters and saving an attachment to Cat Space."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import re
import time
from email import message_from_bytes
from email.utils import parseaddr
from pathlib import Path
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from app.logging_setup import log_event
from app.mail_api import _creds, _fail, _server, _state, router
from app.plugins import email_plugin
from app.workspace_dir import WORKSPACE_DIR

SPAM_EXAMPLES = 5          # of each kind before the words are trusted
SPAM_SURE = 0.95
_jobs: dict[str, dict[str, Any]] = {}


def _read(name: str, empty: Any) -> Any:
    try:
        data = json.loads((Path(WORKSPACE_DIR) / name).read_text(encoding="utf-8"))
        return data if isinstance(data, type(empty)) else empty
    except (OSError, ValueError):
        return empty


def _write(name: str, data: Any) -> None:
    (Path(WORKSPACE_DIR) / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _parts(letter_id: str) -> tuple[str, str, Any]:
    account, folder, uid = json.loads(letter_id)
    return account, folder, int(uid) if str(uid).isdigit() else uid


async def _raw(letter_id: str) -> bytes:
    account, folder, uid = _parts(letter_id)
    got = await _server("email:getRaw", await _creds(account), folder=folder, uid=uid)
    return base64.b64decode(got["content"])


@router.post("/raw")
async def raw(request: Request) -> Any:
    try:
        data = await _raw((await request.json())["letter"])
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"content": base64.b64encode(data).decode("ascii")}


# ---- calendar invitations --------------------------------------------------------------------------------------------

async def _invitation(letter_id: str) -> tuple[str, dict[str, Any], bytes]:
    from app import calendar_watch

    account, folder, uid = _parts(letter_id)
    creds = await _creds(account)
    message = await _server("email:getMessage", creds, folder=folder, uid=uid)
    for one in message.get("attachments") or []:
        if str(one.get("contentType") or "").lower() in ("text/calendar", "application/ics") \
                or str(one.get("filename") or "").lower().endswith(".ics"):
            got = await _server("email:downloadAttachment", creds, folder=folder, uid=uid, attachmentIndex=one["index"])
            data = base64.b64decode(got["content"])
            events = calendar_watch.events_from_ics(data)
            if events:
                return account, events[0], data
    raise ValueError("there is no invitation in this letter")


@router.post("/invite")
async def invite(request: Request) -> Any:
    try:
        _account, event, data = await _invitation((await request.json())["letter"])
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    method = re.search(rb"(?mi)^METHOD:([A-Z]+)", data)
    organizer = event.get("organizer") or {}
    return {
        "title": event.get("summary") or "", "where": event.get("location") or "",
        "start": event["start"].isoformat(), "end": event["end"].isoformat(), "allDay": bool(event.get("allDay")),
        "who": organizer.get("email") or "", "method": method.group(1).decode() if method else "REQUEST",
    }


@router.post("/invite-answer")
async def invite_answer(request: Request) -> Any:
    """{"letter", "status": accepted|tentative|declined, "lang"}: into the calendar, and the answer to the organizer."""
    from app import invitations, user_calendar

    try:
        body = await request.json()
        account, event, data = await _invitation(body["letter"])
        sender = (event.get("organizer") or {}).get("email") or ""
        invitations.take_in(WORKSPACE_DIR, data, "", account, sender)
        stored = user_calendar.find_by_uid(WORKSPACE_DIR, event["uid"])
        if not stored:
            raise ValueError("the event did not get into the calendar")
        letter = await invitations.draft(WORKSPACE_DIR, stored["id"], "reply", status=body["status"], sender=account,
                                         lang=body.get("lang") or "en")
        result = await email_plugin.email_send(
            {**await _creds(letter["address"]), **invitations.send_args(letter)}, None)
        if result.get("is_error"):
            raise RuntimeError(str(result.get("text"))[:200])
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


# ---- rules and spam --------------------------------------------------------------------------------------------------

def _words(letter: dict[str, Any]) -> set[str]:
    text = f"{letter.get('subject') or ''} {letter.get('preview') or ''} {parseaddr(str(letter.get('from') or ''))[1]}"
    return set(re.findall(r"[\w@.-]{3,30}", text.casefold()))


def _spam_model() -> dict[str, Any]:
    model = _read("mail-page-spam.json", {})
    return {"spam": 0, "ham": 0, "words": {}, "senders": [], **model}


def learn(letter: dict[str, Any], spam: bool) -> None:
    """The person said a letter is spam, or is not."""
    model = _spam_model()
    kind = 0 if spam else 1
    model["spam" if spam else "ham"] += 1
    for word in _words(letter):
        counts = model["words"].setdefault(word, [0, 0])
        counts[kind] += 1
    address = parseaddr(str(letter.get("from") or ""))[1].lower()
    senders = set(model["senders"])
    model["senders"] = sorted(senders | {address} if spam and address else senders - {address})
    _write("mail-page-spam.json", model)


def is_spam(letter: dict[str, Any]) -> bool:
    """A sender the person marked, or words that are nearly only spam's (once there are enough examples of both)."""
    model = _spam_model()
    if parseaddr(str(letter.get("from") or ""))[1].lower() in model["senders"]:
        return True
    if model["spam"] < SPAM_EXAMPLES or model["ham"] < SPAM_EXAMPLES:
        return False
    odds = []
    for word in _words(letter):
        if word in model["words"]:
            bad = (model["words"][word][0] + 0.5) / (model["spam"] + 1)
            good = (model["words"][word][1] + 0.5) / (model["ham"] + 1)
            odds.append(math.log(bad / good))
    strongest = sorted(odds, key=abs, reverse=True)[:15]
    return len(strongest) >= 5 and 1 / (1 + math.exp(-max(-50, min(50, sum(strongest))))) >= SPAM_SURE


async def sort_new(address: str, folder: str, letters: list[dict[str, Any]], data: dict[str, Any]) -> list[dict[str, Any]]:
    """Spam among the letters that have just come is moved to the mailbox's spam folder; returns the others."""
    creds = await _creds(address)
    if email_plugin._is_pop3(creds) or not data.get("spam") or data["spam"] not in (data.get("folders") or []):
        return letters
    kept = []
    for letter in letters:
        if is_spam(letter):
            try:
                await _server("email:moveMessage", creds, folder=folder, uid=int(letter["uid"]), destFolder=data["spam"])
                continue
            except Exception as exc:  # noqa: BLE001 -- the letter stays where it is and is told about
                log_event("engine", "mail_spam_move_failed", address=address, error=str(exc)[:200])
        kept.append(letter)
    return kept


@router.post("/spam")
async def spam(request: Request) -> Any:
    """{"letter", "spam": bool}: learns, and moves the letter to the spam folder or back to the inbox."""
    try:
        body = await request.json()
        account, folder, uid = _parts(body["letter"])
        creds = await _creds(account)
        message = await _server("email:getMessage", creds, folder=folder, uid=uid)
        learn({"from": message.get("from"), "subject": message.get("subject"),
               "preview": (message.get("text") or "")[:400]}, bool(body["spam"]))
        data = _state["counts"].get(account) or await _server("email:listFolders", creds)
        target = data.get("spam") if body["spam"] else (data.get("inbox") or "INBOX")
        if not target:
            raise ValueError("this mailbox has no spam folder")
        if not email_plugin._is_pop3(creds) and target != folder:
            await _server("email:moveMessage", creds, folder=folder, uid=uid, destFolder=target)
        _state["at"] = 0.0
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


# ---- remind later ----------------------------------------------------------------------------------------------------

@router.post("/snooze")
async def snooze(request: Request) -> Any:
    """{"letter", "until", "from", "subject"}: a reminder in Caroline's own calendar, made by code (no model): when its time
    comes she tells the owner as she does for any reminder. The letter stays where it is."""
    from datetime import datetime

    from app import user_calendar

    try:
        body = await request.json()
        account, folder, uid = _parts(body["letter"])
        start = datetime.fromtimestamp(float(body["until"])).astimezone()
        user_calendar.add(WORKSPACE_DIR, {
            "title": f"Letter: {body.get('from') or '?'} - {body.get('subject') or ''}".strip(" -"), "start": start.isoformat(),
            "end": start.isoformat(), "allDay": False, "alarms": [0], "source": "letter", "mailbox": account,
            "description": f"Mailbox {account}, folder \"{folder}\", uid {uid}. Read it with email_get_message.",
        })
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


# ---- Cat Space -------------------------------------------------------------------------------------------------------

async def _catspace() -> Path:
    """The folder Cat Space is mounted at, by the RoCat that hosts her."""
    control, token = os.environ.get("CAROLINE_ROCAT_CONTROL"), os.environ.get("CAROLINE_ROCAT_CONTROL_TOKEN")
    if not control or not token:
        raise ValueError("Cat Space is RoCat's: this is not running in RoCat")
    async with httpx.AsyncClient(timeout=20) as client:
        status = (await client.get(f"http://{control}/catspace", headers={"X-RoCat-Token": token})).json()
    if not status.get("mounted") or not status.get("drive"):
        raise ValueError("Cat Space is not connected: connect it in the RoCat settings")
    drive = str(status["drive"])
    return Path(drive + "\\" if drive.endswith(":") else drive)


@router.post("/to-catspace")
async def to_catspace(request: Request) -> Any:
    try:
        body = await request.json()
        account, folder, uid = _parts(body["letter"])
        got = await _server("email:downloadAttachment", await _creds(account), folder=folder, uid=uid,
                            attachmentIndex=int(body["index"]))
        target = await _catspace() / "Mail"
        data = base64.b64decode(got["content"])
        name = Path(got.get("filename") or "attachment").name

        def store() -> str:
            target.mkdir(exist_ok=True)
            path, n = target / name, 1
            while path.exists():
                n += 1
                path = target / f"{Path(name).stem} ({n}){Path(name).suffix}"
            path.write_bytes(data)
            return str(path)

        saved = await asyncio.to_thread(store)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"path": saved}
