"""Conversations in RoCat's mail page, and Caroline in it: what waits for the owner's reaction, asking her about a
letter, help with the text being written."""

from __future__ import annotations

import asyncio
import json
from email.utils import parseaddr
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app import action_ledger, email_thread, mail_reports
from app.logging_setup import log_event
from app.mail_api import _creds, _epoch, _fail, _letter_id, _server, _state, _who, router
from app.plugins import email_plugin
from app.workspace_dir import WORKSPACE_DIR

SESSIONS: dict[str, Any] = {}          # main.py gives its chat sessions here
CHAT_TAB = "1"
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
        ledger = action_ledger.recent(WORKSPACE_DIR, 24.0 * 365)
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
                    "byCaroline": mine and email_thread.logged_send(m, ledger) is not None,
                }

        await asyncio.gather(*(one(p) for p in places))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"letters": sorted(found.values(), key=lambda m: m["date"])}


@router.get("/waiting")
async def waiting() -> Any:
    """The important letters still waiting for the owner's reaction, by Caroline's own ledger."""
    out = []
    for account, data in _state["counts"].items():
        folder = data.get("inbox") or "INBOX"
        for m in mail_reports.awaiting_reaction(WORKSPACE_DIR, account, folder, set()):
            out.append({"id": _letter_id(account, folder, m["uid"]), "account": account, "from": _who(m.get("from")),
                        "address": parseaddr(m.get("from") or "")[1], "subject": m.get("subject") or "",
                        "date": _epoch(m.get("date"))})
    return {"letters": sorted(out, key=lambda m: m["date"], reverse=True)}


@router.post("/reacted")
async def reacted(request: Request) -> Any:
    """The owner deals with an important letter, or says it is not one: no more reminders, and it is marked read."""
    try:
        account, folder, uid = json.loads((await request.json())["letter"])
        mail_reports.record_feedback(WORKSPACE_DIR, account, folder, [{"uid": uid}])
        creds = await _creds(account)
        if not email_plugin._is_pop3(creds):
            await _server("email:markFlag", creds, folder=folder, uid=int(uid), flag="\\Seen", set=True)
        _state["version"] += 1
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


@router.post("/ask")
async def ask(request: Request) -> Any:
    """{"letter"?, "question"}: the question goes into Caroline's chat, as if typed there, with the letter named."""
    try:
        body = await request.json()
        text = str(body["question"]).strip()
        if body.get("letter"):
            account, folder, uid = json.loads(body["letter"])
            text += (f"\n\n[The letter meant: mailbox {account}, folder \"{folder}\", uid {uid}. Read it with "
                     "email_get_message (email_get_thread if it is part of a correspondence) before answering. An answer "
                     "you prepare goes to drafts with email_save_draft; do not send it unless the owner tells you to.]")
        session = SESSIONS.get(CHAT_TAB)
        if session is None:          # her window has not been opened yet: the page opens it and asks again
            return JSONResponse({"error": "not ready"}, status_code=503)
        session.submit_or_try_small_model(text)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


@router.post("/write-help")
async def write_help(request: Request) -> Any:
    from app.plugins.voice_api import _run_local_microagent

    body = await request.json()
    given = {"instruction": str(body.get("instruction") or ""), "text": str(body.get("text") or ""),
             "context": str(body.get("context") or "")}
    try:
        result = await _run_local_microagent("mail.write", "app.microagents.mail_write", given)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    output = (result or {}).get("output") or {}
    if (result or {}).get("status") != "ok" or not output.get("text"):
        log_event("engine", "mail_write_failed", error=str((result or {}).get("error"))[:200])
        return JSONResponse({"error": str((result or {}).get("error") or "Caroline cannot help now")[:200]}, status_code=502)
    return {"text": output["text"]}
