"""The rest of RoCat's mail page: the source of a letter, import and export of mailboxes, calendar invitations, rules,
spam, snoozed letters and saving an attachment to Cat Space."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import re
import tempfile
import time
import uuid
from email import message_from_bytes
from email.utils import parseaddr
from mailbox import mbox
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


# ---- import and export -----------------------------------------------------------------------------------------------

def split_letters(data: bytes) -> list[bytes]:
    """The letters of an .mbox file, or the one letter of an .eml."""
    if not data.startswith(b"From "):
        return [data]
    handle, path = tempfile.mkstemp(suffix=".mbox")
    try:
        os.write(handle, data)
        os.close(handle)
        box = mbox(path, create=False)
        out = [box.get_bytes(key) for key in box.keys()]
        box.close()
        return out
    finally:
        os.unlink(path)


def _start(total: int, work: Any) -> str:
    job = uuid.uuid4().hex
    state = _jobs[job] = {"done": 0, "total": total, "finished": False, "error": None, "path": None}

    async def run() -> None:
        try:
            await work(state)
        except Exception as exc:  # noqa: BLE001
            state["error"] = str(exc)[:200]
            log_event("engine", "mail_job_failed", error=str(exc)[:200])
        state["finished"] = True

    state["task"] = asyncio.ensure_future(run())
    return job


@router.post("/job")
async def job(request: Request) -> Any:
    state = _jobs.get((await request.json()).get("job"))
    if not state:
        return JSONResponse({"error": "no such job"}, status_code=404)
    return {k: v for k, v in state.items() if k != "task"}


@router.post("/import")
async def import_letters(request: Request) -> Any:
    """{"account", "folder", "content"}: an .eml or .mbox file (base64) into a folder of the mailbox."""
    try:
        body = await request.json()
        creds = await _creds(body["account"])
        if email_plugin._is_pop3(creds):
            raise ValueError("a POP3 mailbox cannot take letters in")
        letters = split_letters(base64.b64decode(body["content"]))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)

    async def work(state: dict[str, Any]) -> None:
        for one in letters:
            await _server("email:upload", creds, folder=body.get("folder") or "INBOX",
                          content=base64.b64encode(one).decode("ascii"))
            state["done"] += 1
        _state["at"] = 0.0

    return {"job": _start(len(letters), work)}


def _downloads() -> Path:
    path = Path.home() / "Downloads"
    path.mkdir(exist_ok=True)
    return path


@router.post("/export")
async def export(request: Request) -> Any:
    """{"account", "folder"}: the whole folder into an .mbox file in Downloads."""
    try:
        body = await request.json()
        account, folder = body["account"], body.get("folder") or "INBOX"
        creds = await _creds(account)
        uids: list[Any] = []
        before = None
        while True:
            page = await _server("email:listMessages", creds, folder=folder, limit=200, preview=False,
                                 **({"beforeUid": before} if before else {}))
            uids += [m["uid"] for m in page.get("messages") or []]
            before = page.get("nextBeforeUid")
            if not before:
                break
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    name = re.sub(r"[^\w.@-]+", "_", f"{account}-{folder}")
    path = _downloads() / f"{name}.mbox"

    async def work(state: dict[str, Any]) -> None:
        box = mbox(str(path))
        box.clear()
        try:
            for uid in reversed(uids):
                got = await _server("email:getRaw", creds, folder=folder, uid=int(uid) if str(uid).isdigit() else uid)
                box.add(message_from_bytes(base64.b64decode(got["content"])))
                state["done"] += 1
        finally:
            box.flush()
            box.close()
        state["path"] = str(path)

    return {"job": _start(len(uids), work)}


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

def rules() -> list[dict[str, Any]]:
    return _read("mail-page-rules.json", [])


def matches(rule: dict[str, Any], letter: dict[str, Any]) -> bool:
    sender, subject = str(rule.get("from") or "").casefold(), str(rule.get("subject") or "").casefold()
    if not sender and not subject:
        return False
    return (not sender or sender in str(letter.get("from") or "").casefold()) \
        and (not subject or subject in str(letter.get("subject") or "").casefold())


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
    """Rules and spam on letters that have just come; returns the ones still to be told about."""
    kept = []
    creds = await _creds(address)
    pop = email_plugin._is_pop3(creds)
    for letter in letters:
        rule = next((r for r in rules() if matches(r, letter)), None)
        action = rule["action"] if rule else ("move" if data.get("spam") and is_spam(letter) else None)
        target = (rule or {}).get("folder") or data.get("spam")
        try:
            if action == "move" and not pop and target in (data.get("folders") or []):
                await _server("email:moveMessage", creds, folder=folder, uid=int(letter["uid"]), destFolder=target)
                continue
            if action == "flag" and not pop:
                await _server("email:markFlag", creds, folder=folder, uid=int(letter["uid"]), flag="\\Flagged", set=True)
        except Exception as exc:  # noqa: BLE001 -- the letter stays where it is and is told about
            log_event("engine", "mail_rule_failed", address=address, error=str(exc)[:200])
        if action != "mute":
            kept.append(letter)
    return kept


@router.get("/rules")
async def get_rules() -> Any:
    return {"rules": rules()}


@router.post("/rules")
async def set_rules(request: Request) -> Any:
    given = (await request.json()).get("rules") or []
    kept = [{k: str(r.get(k) or "") for k in ("from", "subject", "action", "folder")} for r in given
            if r.get("action") in ("move", "flag", "mute") and (r.get("from") or r.get("subject"))]
    _write("mail-page-rules.json", kept)
    return {"rules": kept}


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


# ---- snooze ----------------------------------------------------------------------------------------------------------

def snoozed(now: float | None = None) -> set[str]:
    """The letters put off until later."""
    return {k for k, v in _read("mail-page-snooze.json", {}).items() if v.get("until", 0) > (now or time.time())}


def woken(now: float | None = None) -> list[dict[str, Any]]:
    """The letters whose time has come, each once; they are told like new ones."""
    values = _read("mail-page-snooze.json", {})
    due = {k: v for k, v in values.items() if v.get("until", 0) <= (now or time.time())}
    if due:
        _write("mail-page-snooze.json", {k: v for k, v in values.items() if k not in due})
        _state["version"] += 1
    return [{"id": k, "from": v.get("from") or "", "subject": v.get("subject") or "", "preview": ""} for k, v in due.items()]


@router.post("/snooze")
async def snooze(request: Request) -> Any:
    body = await request.json()
    values = _read("mail-page-snooze.json", {})
    values[body["letter"]] = {"until": float(body["until"]), "from": body.get("from"), "subject": body.get("subject")}
    _write("mail-page-snooze.json", values)
    _state["version"] += 1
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
