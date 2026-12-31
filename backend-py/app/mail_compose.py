"""Writing letters in RoCat's mail page: drafts, the outbox (undo and send later), replies, forwards, attachments.

A letter being written is one JSON file in the workspace (mail-drafts/<id>.json) with its attachments beside it, so
closing the tab or restarting loses nothing. "Send" puts it in the outbox: it leaves after the undo time or at the time
asked for, by email_plugin.email_send. A draft is also mirrored to the mailbox's drafts folder, where the person's
other mail programs see it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
import time
import uuid
from email.utils import formataddr, getaddresses, parseaddr
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from app.email_thread import html_to_text
from app.logging_setup import log_event
from app import mail_cache, mail_news
from app.mail_api import _creds, _fail, _server, _state, router
from app.plugins import email_plugin
from app.workspace_dir import WORKSPACE_DIR

UNDO_S = 8
MIRROR_AFTER_S = 15
RETRY_OFFLINE_S = 60
_FIELDS = ("sender", "account", "to", "cc", "bcc", "subject", "html", "text", "inReplyTo", "references", "answers")
_INLINE = re.compile(r'src="data:(image/[\w.+-]+);base64,([^"]+)"')

_worker: asyncio.Task[None] | None = None
_wake: asyncio.Event | None = None
_mirrors: dict[str, asyncio.Task[None]] = {}
_sending: set[str] = set()


def _root() -> Path:
    path = Path(WORKSPACE_DIR) / "mail-drafts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path(draft_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id or ""):
        raise ValueError("no such letter")
    return _root() / f"{draft_id}.json"


def _files_dir(draft_id: str) -> Path:
    _path(draft_id)
    return _root() / f"{draft_id}.files"


def load(draft_id: str) -> dict[str, Any]:
    try:
        return json.loads(_path(draft_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError("no such letter") from None


def _store(draft: dict[str, Any]) -> None:
    path = _path(draft["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _all() -> list[dict[str, Any]]:
    out = []
    for path in _root().glob("*.json"):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            log_event("engine", "mail_draft_unreadable", file=path.name)
    return sorted(out, key=lambda d: d.get("updated", 0), reverse=True)


def _new(account: str, **fields: Any) -> dict[str, Any]:
    draft = {"id": uuid.uuid4().hex, "account": account, "to": [], "cc": [], "bcc": [], "subject": "", "html": "",
             "text": "", "inReplyTo": None, "references": None, "answers": None, "files": [], "state": "draft",
             "at": None, "error": None, "updated": time.time(), **fields}
    return draft


def _keep_file(draft: dict[str, Any], name: str, kind: str, data: bytes) -> dict[str, Any]:
    folder = _files_dir(draft["id"])
    folder.mkdir(exist_ok=True)
    key = uuid.uuid4().hex
    (folder / key).write_bytes(data)
    entry = {"key": key, "name": Path(name or "file").name, "type": kind or "application/octet-stream", "size": len(data)}
    draft["files"].append(entry)
    return entry


def outbox_counts() -> dict[str, int]:
    drafts = _all()
    return {"outbox": sum(d["state"] in ("queued", "sending") for d in drafts),
            "failed": sum(d["state"] in ("failed", "interrupted") for d in drafts)}


# ---- the server's copy of a draft ------------------------------------------------------------------------------------

def _people(values: list[str]) -> list[str]:
    return [formataddr(pair, "utf-8") if not pair[0].isascii() else formataddr(pair)
            for pair in getaddresses([str(v) for v in values or []]) if pair[1]]


def _wire_files(draft: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"path": str(_files_dir(draft["id"]) / f["key"]), "filename": f["name"], "contentType": f["type"]}
            for f in draft["files"]]


async def _mirror(draft_id: str) -> None:
    await asyncio.sleep(MIRROR_AFTER_S)
    try:
        draft = load(draft_id)
        creds = await _creds(draft["account"])
        if draft["state"] != "draft" or email_plugin._is_pop3(creds):
            return
        extra: dict[str, Any] = {k: draft[k] for k in ("to", "cc", "bcc", "subject", "inReplyTo", "references") if draft.get(k)}
        extra["html" if draft.get("html") else "text"] = draft.get("html") or draft.get("text") or ""
        if draft["files"]:
            extra["attachments"] = email_plugin._wire_attachments(_wire_files(draft))
        if draft.get("serverUid"):
            extra["replaceUid"] = draft["serverUid"]
        saved = await _server("email:saveDraft", creds, **extra)
        draft = load(draft_id)          # typing goes on meanwhile
        draft.update(serverUid=saved.get("uid"), serverFolder=saved.get("folder"))
        _store(draft)
    except ValueError:
        return                          # thrown away or sent meanwhile
    except Exception as exc:  # noqa: BLE001 -- the local draft is the one that counts
        log_event("engine", "mail_draft_mirror_failed", error=str(exc)[:200])


def _mirror_later(draft_id: str) -> None:
    task = _mirrors.get(draft_id)
    if task and not task.done():
        task.cancel()
    _mirrors[draft_id] = asyncio.ensure_future(_mirror(draft_id))


async def _drop_server_copy(draft: dict[str, Any]) -> None:
    if not draft.get("serverUid"):
        return
    try:
        await _server("email:deleteMessage", await _creds(draft["account"]), folder=draft["serverFolder"],
                      uid=draft["serverUid"], purge=True)
    except Exception as exc:  # noqa: BLE001 -- a stale draft on the server is not worth an error
        log_event("engine", "mail_draft_server_delete_failed", error=str(exc)[:200])


def _erase(draft_id: str) -> None:
    task = _mirrors.pop(draft_id, None)
    if task and not task.done():
        task.cancel()
    _path(draft_id).unlink(missing_ok=True)
    shutil.rmtree(_files_dir(draft_id), ignore_errors=True)


# ---- sending ---------------------------------------------------------------------------------------------------------

def _offline(exc: BaseException) -> bool:
    """Nothing left this machine: safe to try again by itself."""
    seen: BaseException | None = exc
    while seen:
        if "Connect" in type(seen).__name__:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _inline(html: str) -> tuple[str, list[dict[str, str]]]:
    """Pictures pasted into the text -> parts of the letter referred to by cid."""
    images: list[dict[str, str]] = []

    def replace(match: re.Match[str]) -> str:
        cid = uuid.uuid4().hex
        images.append({"cid": cid, "content_type": match.group(1), "content": match.group(2),
                       "filename": f"image{len(images) + 1}.{match.group(1).split('/')[1].split('+')[0]}"})
        return f'src="cid:{cid}"'

    return _INLINE.sub(replace, html), images


async def _send(draft: dict[str, Any]) -> None:
    creds = await _creds(draft["account"])
    html, images = _inline(draft.get("html") or "")
    name = (_state.get("names") or {}).get(draft["account"], "")
    args: dict[str, Any] = {
        **creds, "address": draft["account"], "to": _people(draft["to"]), "cc": _people(draft["cc"]) or None,
        "bcc": _people(draft["bcc"]) or None, "subject": draft["subject"], "text": draft.get("text") or " ",
        "inReplyTo": draft.get("inReplyTo"), "references": draft.get("references"),
        "attachments": _wire_files(draft) or None, "_reply_ok": True,
    }
    if html:
        args["html"] = html
    if images:
        args["inlineImages"] = images
    sender = draft.get("sender") or draft["account"]
    if sender != draft["account"] and sender not in identities().get(draft["account"], {}).get("aliases", []):
        sender = draft["account"]
    if name or sender != draft["account"]:
        args["from"] = formataddr((name, sender), "utf-8") if not name.isascii() else formataddr((name, sender))
    result = await email_plugin.email_send({k: v for k, v in args.items() if v is not None}, None)
    if result.get("is_error"):
        raise RuntimeError(str(result.get("text"))[:300])


async def _answered(draft: dict[str, Any]) -> None:
    if not draft.get("answers"):
        return
    try:
        account, folder, uid = json.loads(draft["answers"])
        creds = await _creds(account)
        if not email_plugin._is_pop3(creds):
            await _server("email:markFlag", creds, folder=folder, uid=int(uid), flag="\\Answered", set=True)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "mail_answered_mark_failed", error=str(exc)[:200])


async def send_due(now: float | None = None) -> None:
    """Everything in the outbox whose time has come."""
    for draft in _all():
        if draft["state"] == "sending" and draft["id"] not in _sending:
            # the program stopped while it was going: it may have gone, so it is not sent again by itself
            draft.update(state="interrupted", updated=time.time())
            _store(draft)
            _state["version"] += 1
        if draft["state"] != "queued" or (draft.get("at") or 0) > (now or time.time()):
            continue
        _sending.add(draft["id"])
        draft["state"] = "sending"
        _store(draft)
        try:
            await _send(draft)
        except Exception as exc:  # noqa: BLE001 -- the reason stays with the letter
            log_event("engine", "mail_send_failed", error=str(exc)[:300])
            if _offline(exc):
                draft.update(state="queued", at=time.time() + RETRY_OFFLINE_S, error=str(exc)[:300])
            else:
                draft.update(state="failed", error=str(exc)[:300])
            _store(draft)
        else:
            _erase(draft["id"])
            await _drop_server_copy(draft)
            await _answered(draft)
            _state["at"] = 0.0
        finally:
            _sending.discard(draft["id"])
            _state["version"] += 1


async def _work() -> None:
    assert _wake is not None
    while True:
        try:
            await send_due()
        except Exception as exc:  # noqa: BLE001 -- the outbox never stops
            log_event("engine", "mail_outbox_failed", error=str(exc)[:200])
        waits = [d["at"] - time.time() for d in _all() if d["state"] == "queued" and d.get("at")]
        _wake.clear()
        try:
            await asyncio.wait_for(_wake.wait(), timeout=max(0.2, min(waits)) if waits else 3600)
        except asyncio.TimeoutError:
            pass


def ensure_worker() -> None:
    """Started by the first request of the page or the toolbar, so what waited through a restart goes out."""
    global _worker, _wake
    if _worker is None or _worker.done():
        _wake = asyncio.Event()
        _worker = asyncio.ensure_future(_work())
    assert _wake is not None
    _wake.set()


# ---- the page's requests ---------------------------------------------------------------------------------------------

def _view(draft: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in draft.items() if k not in ("serverUid", "serverFolder")}


@router.post("/compose")
async def compose(request: Request) -> Any:
    """{"mode": new|reply|replyAll|forward|draft, "account", "letter", "to"} -> the draft the editor opens with."""
    body = await request.json()
    mode = body.get("mode") or "new"
    try:
        if mode == "new":
            to = [body["to"]] if body.get("to") else []
            return _view(_new(body["account"], to=to, subject=body.get("subject") or "", text=body.get("body") or ""))
        account, folder, uid = json.loads(body["letter"])
        creds = await _creds(account)
        number = int(uid) if uid.isdigit() else uid
        original = await _server("email:getMessage", creds, folder=folder, uid=number)
        text = original.get("text") or html_to_text(original.get("html") or "")
        quote = {"from": original.get("from") or "", "date": original.get("date") or "", "to": original.get("to") or "",
                 "subject": original.get("subject") or "", "text": text.strip()}
        if mode in ("reply", "replyAll"):
            fields = email_plugin.reply_fields(original, account, mode == "replyAll")
            draft = _new(account, to=fields["to"], cc=fields.get("cc") or [], subject=fields["subject"],
                         inReplyTo=fields.get("inReplyTo"), references=fields.get("references"), answers=body["letter"])
        else:
            subject = str(original.get("subject") or "")
            if mode == "forward" and not re.match(r"^\s*(fwd?|пересл)\s*:", subject, re.IGNORECASE):
                subject = f"Fwd: {subject}".strip()
            draft = _new(account, subject=subject)
            if mode == "draft":          # a draft written elsewhere, continued here
                draft.update(to=getaddresses_list(original.get("to")), cc=getaddresses_list(original.get("cc")),
                             html=original.get("html") or "", text=text, serverUid=number, serverFolder=folder)
                quote = None
            for one in original.get("attachments") or []:
                got = await _server("email:downloadAttachment", creds, folder=folder, uid=number, attachmentIndex=one["index"])
                _keep_file(draft, got.get("filename"), got.get("contentType"), base64.b64decode(got.get("content") or ""))
            if draft["files"]:
                _store(draft)
        return {**_view(draft), "quote": quote}
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


def getaddresses_list(value: str | None) -> list[str]:
    return [formataddr(pair) for pair in getaddresses([value or ""]) if pair[1]]


@router.post("/draft")
async def save(request: Request) -> Any:
    """Keeps what is in the editor. A new letter gets its file here, on the first change."""
    body = await request.json()
    try:
        try:
            draft = load(body["id"])
        except ValueError:
            draft = _new(body["account"], id=body["id"])
            _path(draft["id"])
        if draft["state"] == "sending":
            raise ValueError("the letter is being sent")
        draft.update({k: body[k] for k in _FIELDS if k in body})
        if "files" in body:          # what stays attached
            kept = set(body["files"])
            for gone in [f for f in draft["files"] if f["key"] not in kept]:
                (_files_dir(draft["id"]) / gone["key"]).unlink(missing_ok=True)
            draft["files"] = [f for f in draft["files"] if f["key"] in kept]
        draft.update(state="draft", at=None, error=None, updated=time.time())
        _store(draft)
        _mirror_later(draft["id"])
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return _view(draft)


@router.post("/attach")
async def attach(request: Request) -> Any:
    body = await request.json()
    try:
        try:
            draft = load(body["id"])
        except ValueError:
            draft = _new(body["account"], id=body["id"])
        entry = _keep_file(draft, body.get("name"), body.get("type"), base64.b64decode(body["content"]))
        draft["updated"] = time.time()
        _store(draft)
        _mirror_later(draft["id"])
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return entry


@router.get("/drafts")
async def drafts() -> Any:
    ensure_worker()
    return {"drafts": [{k: d.get(k) for k in ("id", "account", "to", "subject", "state", "at", "error", "updated")}
                       for d in _all()]}


@router.post("/open-draft")
async def open_draft(request: Request) -> Any:
    try:
        return _view(load((await request.json())["id"]))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


@router.post("/send")
async def send(request: Request) -> Any:
    """{"id", "at"?}: into the outbox. Without a time it leaves after the undo time."""
    body = await request.json()
    try:
        draft = load(body["id"])
        if not _people(draft["to"] + draft["cc"] + draft["bcc"]):
            return JSONResponse({"error": "no recipient"}, status_code=400)
        at = float(body.get("at") or 0) or time.time() + float(mail_news.settings()["undoSeconds"])
        draft.update(state="queued", at=at, error=None, updated=time.time())
        _store(draft)
        ensure_worker()
        _state["version"] += 1
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"id": draft["id"], "at": at}


@router.post("/cancel")
async def cancel(request: Request) -> Any:
    """Takes a letter back out of the outbox. Too late once it is going."""
    try:
        draft = load((await request.json())["id"])
        if draft["state"] == "sending":
            return JSONResponse({"error": "too late"}, status_code=409)
        draft.update(state="draft", at=None, error=None, updated=time.time())
        _store(draft)
        _state["version"] += 1
    except ValueError:
        return JSONResponse({"error": "too late"}, status_code=409)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return _view(draft)


@router.post("/discard")
async def discard(request: Request) -> Any:
    try:
        draft = load((await request.json())["id"])
    except ValueError:
        return {"ok": True}
    _erase(draft["id"])
    await _drop_server_copy(draft)
    _state["version"] += 1
    return {"ok": True}


@router.post("/file")
async def file(request: Request) -> Any:
    """One attachment of a letter, to be saved by the browser."""
    try:
        body = await request.json()
        account, folder, uid = json.loads(body["letter"])
        got = await _server("email:downloadAttachment", await _creds(account), folder=folder,
                            uid=int(uid) if uid.isdigit() else uid, attachmentIndex=int(body["index"]))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"name": got.get("filename") or "attachment", "type": got.get("contentType"), "content": got.get("content")}


async def _move_in_mailbox(letter: str, to: str) -> str:
    """The letter deleted (to == trash) or moved to junk, the archive or a folder of its own mailbox; returns the mailbox."""
    account, folder, uid = json.loads(letter)
    creds = await _creds(account)
    number = int(uid) if uid.isdigit() else uid
    if to == "trash":
        await _server("email:deleteMessage", creds, folder=folder, uid=number)
    else:
        data = await _server("email:listFolders", creds)
        names = data.get("folders") or []
        if to == "junk":
            target = data.get("spam")
        elif to == "archive":
            target = next((n for n in names if n.lower().split(".")[-1].split("/")[-1] in ("archive", "archives")), None)
            if not target:
                await _server("email:createFolder", creds, path="Archive")
                target = "Archive"
        else:
            target = to if to in names else None
        if not target:
            raise ValueError("this mailbox has no such folder")
        await _server("email:moveMessage", creds, folder=folder, uid=number, destFolder=target)
    mail_cache.drop([letter])
    return account


@router.post("/move")
async def move(request: Request) -> Any:
    """{"letter", "to": trash|archive|junk|<folder>} -- delete, archive, spam, move."""
    try:
        body = await request.json()
        _refresh_behind(await _move_in_mailbox(body["letter"], body.get("to") or "trash"))
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


async def _target_folder(creds: dict[str, Any], to: str) -> str:
    """The folder of this mailbox a letter goes to: junk and archive by their role (the archive is made when there is none)."""
    data = _state["counts"].get(str(creds.get("address") or "").lower()) or await _server("email:listFolders", creds)
    names = data.get("folders") or []
    if to == "junk":
        target = data.get("spam")
    elif to == "archive":
        target = next((n for n in names if n.lower().split(".")[-1].split("/")[-1] in ("archive", "archives")), None)
        if not target:
            await _server("email:createFolder", creds, path="Archive")
            target = "Archive"
    else:
        target = to if to in names else None
    if not target:
        raise ValueError("this mailbox has no such folder")
    return target


@router.post("/bulk")
async def bulk(request: Request) -> Any:
    """{"letters": [id, ...], "action": seen|unseen|trash|archive|junk|move|transfer, "to"?, "account"?, "folder"?}: one action on
    many letters. The letters of one folder go to the server together (one command each); only the mailboxes they touch are
    read again afterwards. "move": to a folder of their own mailbox; "transfer": into a folder of any mailbox."""
    try:
        body = await request.json()
        action, letters = str(body["action"]), [json.loads(x) for x in body["letters"]]
        if not letters:
            return {"ok": True, "done": 0}
        groups: dict[tuple[str, str], list[Any]] = {}
        for account, folder, uid in letters:
            groups.setdefault((account, folder), []).append(int(uid) if str(uid).isdigit() else uid)
        touched = {a for a, _ in groups}
        if action == "transfer":
            dest_account, dest_folder = str(body["account"]).lower(), str(body["folder"])
            touched.add(dest_account)
            for account, folder, uid in letters:
                if account == dest_account:
                    continue
                known = (_state["counts"].get(dest_account) or {}).get("folders") or []
                if dest_folder not in known:
                    raise ValueError("this mailbox has no such folder")
                from app.mail_extra import _raw

                raw = await _raw(json.dumps([account, folder, str(uid)]))
                await _server("email:upload", await _creds(dest_account), folder=dest_folder, content=base64.b64encode(raw).decode("ascii"))
                await _server("email:deleteMessage", await _creds(account), folder=folder, uid=int(uid) if str(uid).isdigit() else uid)
        for (account, folder), uids in groups.items():
            if action == "transfer" and account != dest_account:
                continue
            creds = await _creds(account)
            target = {"uid": uids[0]} if len(uids) == 1 else {"uids": uids}
            if action in ("seen", "unseen"):
                if not email_plugin._is_pop3(creds):
                    await _server("email:markFlag", creds, folder=folder, **target, flag="\\Seen", set=action == "seen")
            elif action == "trash":
                await _server("email:deleteMessage", creds, folder=folder, **target)
            elif action in ("archive", "junk", "move", "transfer"):
                to = {"move": str(body.get("to") or ""), "transfer": dest_folder if action == "transfer" else ""}.get(action, action)
                dest = await _target_folder(creds, to)
                if dest != folder:
                    await _server("email:moveMessage", creds, folder=folder, **target, destFolder=dest)
            else:
                raise ValueError("unknown action")
        ids = [str(x) for x in body["letters"]]
        if action in ("seen", "unseen"):
            mail_cache.mark(ids, action == "seen")
        else:
            mail_cache.drop(ids)
        _refresh_behind(*touched)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True, "done": len(letters)}


@router.post("/transfer")
async def transfer(request: Request) -> Any:
    """{"letter", "account", "folder"}: the letter into that folder of that mailbox -- in the same mailbox it is moved, into
    another one it is copied there (raw) and taken out of the first. The counts are read again behind the answer."""
    try:
        body = await request.json()
        source, folder, uid = json.loads(body["letter"])
        account, target = str(body["account"]).lower(), str(body["folder"])
        if account == source:
            if target == folder:
                return {"ok": True}
            await _move_in_mailbox(body["letter"], target)
        else:
            known = (_state["counts"].get(account) or {}).get("folders") or []
            if target not in known:
                raise ValueError("this mailbox has no such folder")
            from app.mail_extra import _raw

            raw = await _raw(body["letter"])
            await _server("email:upload", await _creds(account), folder=target, content=base64.b64encode(raw).decode("ascii"))
            number = int(uid) if str(uid).isdigit() else uid
            await _server("email:deleteMessage", await _creds(source), folder=folder, uid=number)
            mail_cache.drop([body["letter"]])
        _refresh_behind(source, account)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


def _refresh_behind(*addresses: str) -> None:
    """Counts of the mailboxes the letter touched, read again without holding the answer back."""
    from app.mail_api import _refresh_one

    async def run() -> None:
        for address in set(addresses):
            try:
                await _refresh_one(address)
            except Exception as exc:  # noqa: BLE001
                log_event("engine", "mail_page_refresh_failed", address=address, error=str(exc)[:200])

    asyncio.ensure_future(run())


@router.post("/identity")
async def identity(request: Request) -> Any:
    """The name letters are sent under and the signature, per mailbox."""
    body = await request.json()
    values = identities()
    values[str(body["id"]).lower()] = {"name": str(body.get("name") or "").replace("\r", " ").replace("\n", " ").strip(),
                                       "signature": str(body.get("signature") or ""),
                                       "aliases": [a.strip() for a in body.get("aliases") or [] if "@" in str(a)]}
    _identities_path().write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
    _state["names"] = {a: v.get("name", "") for a, v in values.items()}
    return {"ok": True}


def _identities_path() -> Path:
    return Path(WORKSPACE_DIR) / "mail-page-identities.json"


def identities() -> dict[str, dict[str, str]]:
    try:
        return json.loads(_identities_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
