"""Conversations in RoCat's mail page, and Caroline in it: what waits for the owner's reaction, asking her about a
letter, help with the text being written."""

from __future__ import annotations

import asyncio
import json
from email.utils import parseaddr
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app import email_thread
from app.logging_setup import log_event
from app.mail_api import _creds, _epoch, _fail, _letter_id, _server, _state, _who, router
from app.plugins import email_plugin
from app.workspace_dir import WORKSPACE_DIR

THREAD_MAX = 100


@router.post("/thread")
async def thread(request: Request) -> Any:
    """The conversation a letter belongs to: the same subject and the same other side, from the letter's folder, the
    inbox and Sent; oldest first, headers and first words only."""
    try:
        account, folder, uid = json.loads((await request.json())["letter"])
        creds = await _creds(account)
        number = int(uid) if uid.isdigit() else uid
        start = await _server("email:getMessage", creds, folder=folder, uid=number)
        key = email_thread.subject_key(start.get("subject"))
        people = set()
        for field in ("from", "to", "cc"):
            people |= email_thread.addresses(start.get(field))
        others = {a for a in people if a != account.lower()}
        words = email_plugin._SUBJECT_QUERY.sub("", str(start.get("subject") or "")).strip()
        if not words or email_plugin._is_pop3(creds):
            return {"letters": []}          # nothing to search by; POP3 would mean downloading the whole mailbox
        data = _state["counts"].get(account) or await _server("email:listFolders", creds)
        places = dict.fromkeys(f for f in (folder, data.get("inbox") or "INBOX", data.get("sent")) if f)
        found: dict[str, dict[str, Any]] = {}

        async def one(place: str) -> None:
            page = await _server("email:listMessages", creds, folder=place, subject=words, limit=THREAD_MAX, preview=True)
            for m in page.get("messages") or []:
                if not email_thread.same_thread(m, key, others):
                    continue
                mine = account.lower() in email_thread.addresses(m.get("from"))
                found[m.get("messageId") or _letter_id(account, place, m.get("uid"))] = {
                    "id": _letter_id(account, place, m.get("uid")), "from": _who(m.get("from")), "mine": mine,
                    "date": _epoch(m.get("date")), "snippet": m.get("preview") or "",
                    "seen": "\\Seen" in (m.get("flags") or []), "flagged": "\\Flagged" in (m.get("flags") or []),
                }

        await asyncio.gather(*(one(p) for p in places))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"letters": sorted(found.values(), key=lambda m: m["date"])}
