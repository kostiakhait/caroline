"""The rest of RoCat's mail page: the source of a letter, import and export of mailboxes, calendar invitations, rules,
spam, snoozed letters and saving an attachment to Cat Space."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from email import message_from_bytes
from email.utils import parseaddr
from pathlib import Path
from typing import Any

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
