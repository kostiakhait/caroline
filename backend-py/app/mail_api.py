"""What RoCat's mail page (chrome://mail) asks, answered with Caroline's mailboxes over the server's email:* commands.

rocatd forwards /mail/* here. The accounts are the ones Caroline already knows (email_credentials): a mailbox added in
the page is hers too, and the other way round. Nothing talks IMAP, POP3 or SMTP on this machine.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import mail_cache, mail_reports
from app.logging_setup import log_event
from app.plugins import contacts_plugin, email_credentials, email_plugin
from app.workspace_dir import WORKSPACE_DIR

router = APIRouter(prefix="/api/mail")

COLORS = ("#C2410C", "#1D4ED8", "#15803D", "#7E22CE", "#B91C1C", "#0F766E")
ROLES = (("inbox", "inbox"), ("sent", "sent"), ("drafts", "drafts"), ("trash", "trash"), ("spam", "junk"))
WEB_MAILS = {
    "gmail.com": "https://mail.google.com/", "googlemail.com": "https://mail.google.com/",
    "outlook.com": "https://outlook.live.com/mail/", "hotmail.com": "https://outlook.live.com/mail/",
    "live.com": "https://outlook.live.com/mail/", "icloud.com": "https://www.icloud.com/mail/",
    "me.com": "https://www.icloud.com/mail/", "mac.com": "https://www.icloud.com/mail/",
}
FRESH_S = 60
TIMEOUT_TRIES = 2     # tries of a server that answers too slowly
RETRY_FOR_S = 240      # a restart of the mail server or of the notes is waited out this long before anything is reported
TRANSIENT = ("502", "503", "504", "bad gateway", "service unavailable", "gateway", "timed out", "timeout", "connection", "reset by peer", "temporarily", "readtimeout", "connecterror", "remoteprotocol", "eof")
ACCOUNT_WAIT_S = 25   # how long one mailbox may take to give its folders and counts

_state: dict[str, Any] = {"at": 0.0, "version": 0, "accounts": [], "counts": {}, "problems": {}}
_refreshing: asyncio.Task[None] | None = None


def _load_kept() -> None:
    """The mailboxes as they were last read, from this computer: the page shows them at once after a restart and they are
    read again behind it. They count as old ("at" a minute and more ago), never as nothing known."""
    kept = mail_cache.get_state()
    if kept and kept.get("counts"):
        _state.update(accounts=list(kept.get("accounts") or []), counts=dict(kept["counts"]),
                      problems=dict(kept.get("problems") or {}), at=time.monotonic() - FRESH_S - 1)
        if kept.get("vault"):
            _state["vault"] = list(kept["vault"])


_load_kept()


def _hidden_path() -> Path:
    return Path(WORKSPACE_DIR) / "mail-page-hidden.json"


def _hidden() -> set[str]:
    """The mailboxes removed from the page on this computer."""
    try:
        return set(json.loads(_hidden_path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def _set_hidden(address: str, hidden: bool) -> None:
    names = _hidden()
    names = names | {address.lower()} if hidden else names - {address.lower()}
    _hidden_path().write_text(json.dumps(sorted(names)), encoding="utf-8")


def _order_path() -> Path:
    return Path(WORKSPACE_DIR) / "mail-page-order.json"


def _order() -> dict[str, Any]:
    """The order the person dragged the mailboxes and their folders into: {"accounts": [...], "folders": {account: [...]}}."""
    try:
        data = json.loads(_order_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {"accounts": [a for a in data.get("accounts", []) if isinstance(a, str)],
            "folders": {k: [n for n in v if isinstance(n, str)] for k, v in (data.get("folders") or {}).items() if isinstance(v, list)}}


def _ordered(addresses: list[str]) -> list[str]:
    kept = _order()["accounts"]
    return sorted(addresses, key=lambda a: (kept.index(a) if a in kept else len(kept), a))


def _watch(address: str, watched: bool) -> None:
    """A mailbox added in the page is the owner's and Caroline watches it; one removed here is no longer watched. A
    mailbox that is Caroline's own was given to her explicitly and stays as it is."""
    from app import wizard

    data = wizard.load(WORKSPACE_DIR)
    roles = dict(data.get("emailRoles") or {})
    if watched and address not in roles:
        roles[address] = "owner"
    elif not watched and roles.get(address) == "owner":
        del roles[address]
    else:
        return
    data["emailRoles"] = roles
    wizard.save(WORKSPACE_DIR, data)


async def _addresses() -> list[str]:
    """Every mailbox Caroline holds (the copies on this machine and the vault notes), less the ones removed here."""
    from app import wizard

    local = [p.stem for p in (Path(WORKSPACE_DIR) / "email-accounts").glob("*.bin")]
    try:
        vault = await retrying(lambda: wizard._vault_mailboxes(strict=True), "notes")
        _state["vault"] = list(vault)
    except Exception:  # noqa: BLE001 -- still nothing after the waiting: the list the page had stays, never a shorter one
        if not _state.get("vault"):
            raise            # nothing known: the page asks again instead of showing a few mailboxes as if they were all
        vault = _state["vault"]
    return sorted({a.lower() for a in [*local, *vault] if "@" in a} - _hidden())


def transient(exc: BaseException) -> bool:
    """A failure that goes by itself (a restart, a dropped connection, a slow answer), as against one that stays (a wrong password)."""
    return isinstance(exc, (asyncio.TimeoutError, ConnectionError, OSError)) or any(t in f"{type(exc).__name__} {exc}".lower() for t in TRANSIENT)


async def retrying(work: Any, what: str = "") -> Any:
    """work() again and again, with a growing pause, while it fails in a way that goes by itself (a restart of the server: 502,
    a dropped connection); the last failure after RETRY_FOR_S. A server that only answers slowly is tried TIMEOUT_TRIES times:
    one silent mailbox must not hold up the list of all the others."""
    began, pause, slow = time.monotonic(), 2.0, 0
    while True:
        try:
            return await work()
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, asyncio.TimeoutError) or "timeout" in f"{type(exc).__name__}".lower():
                slow += 1
                if slow >= TIMEOUT_TRIES:
                    raise
            if not transient(exc) or time.monotonic() - began > RETRY_FOR_S:
                raise
            log_event("engine", "mail_page_retry", what=what, error=str(exc)[:120] or type(exc).__name__, pause=pause)
            await asyncio.sleep(pause)
            pause = min(pause * 1.6, 15.0)


def _has_no_credentials(exc: BaseException) -> bool:
    return isinstance(exc, ValueError) and "No saved credentials" in str(exc)


async def _with_credentials(addresses: list[str]) -> list[str]:
    """The addresses a password is saved for (kept here or in their vault note): the others are not mailboxes of the page."""
    async def has(address: str) -> str | None:
        try:
            await _creds(address)
        except Exception as exc:  # noqa: BLE001 -- only the missing password removes it; anything else is a mailbox with trouble
            if _has_no_credentials(exc):
                return None
        return address

    return [a for a in await asyncio.gather(*(has(a) for a in addresses)) if a]


async def _creds(address: str) -> dict[str, Any]:
    return await email_credentials.fill({"address": address})


READS = ("email:listMessages", "email:getMessage", "email:listFolders", "email:getRaw", "email:discover")


async def _server(command: str, creds: dict[str, Any], **extra: Any) -> dict[str, Any]:
    async def ask() -> dict[str, Any]:
        return await email_plugin._sessions.with_session(lambda session: email_plugin.call_v2(
            command, session=session, **extra, **email_plugin._creds_kwargs(creds)))

    # a read is waited for through a restart of the server; an action (delete, move) is not repeated blindly
    result = await (retrying(ask, command) if command in READS else ask())
    email_credentials.remember_after_success(creds)
    return result


async def _refresh() -> None:
    """Folders and counts of every mailbox; the version grows when something in them changed."""
    accounts, counts, problems = await _addresses(), {}, {}
    accounts = await _with_credentials(accounts)
    _state["loading"] = {"done": 0, "total": len(accounts)}

    async def one(address: str) -> None:
        started = time.monotonic()
        try:
            # a slow mailbox must not hold the page back: it is shown with its trouble and tried again at the next look
            async def look() -> dict[str, Any]:
                return await asyncio.wait_for(_server("email:listFolders", await _creds(address), counts=True), ACCOUNT_WAIT_S)

            counts[address] = await retrying(look, address)
        except Exception as exc:  # noqa: BLE001 -- one mailbox's trouble is shown beside it
            log_event("engine", "mail_page_refresh_failed", address=address, error=str(exc)[:200])
            before = _state["counts"].get(address)
            if before and transient(exc):
                # a slow or restarting server (khait@multi-portal.org answers in 5-30 s) does not take a working mailbox
                # off the page: its folders stay as they were and it is asked again at the next look
                counts[address] = before
            else:
                problems[address] = str(exc)[:200] or "The mail server did not answer in time; it is asked again"
        _state["loading"]["done"] += 1
        if time.monotonic() - started > 5:
            log_event("engine", "mail_page_refresh_took", address=address, seconds=round(time.monotonic() - started, 1))

    await asyncio.gather(*(one(a) for a in accounts))

    async def news(address: str, data: dict[str, Any]) -> None:
        try:
            await mail_news.look(address, data, _state["counts"].get(address))
        except Exception as exc:  # noqa: BLE001 -- notifications never stop the page
            log_event("engine", "mail_news_failed", address=address, error=str(exc)[:200])

    await asyncio.gather(*(news(a, d) for a, d in counts.items()))
    if (accounts, counts, problems) != (_state["accounts"], _state["counts"], _state["problems"]):
        _state["version"] += 1
    _state.update(accounts=accounts, counts=counts, problems=problems, at=time.monotonic(), loading=None)
    _keep_state()


def _keep_state() -> None:
    try:
        mail_cache.put_state(_state)
    except OSError as exc:
        log_event("engine", "mail_cache_write_failed", error=str(exc)[:200])


def _refresh_in_background() -> asyncio.Task[None]:
    global _refreshing
    if _refreshing is None or _refreshing.done():
        _refreshing = asyncio.ensure_future(_refresh())
    return _refreshing


async def _fresh() -> None:
    """Nothing known (or a mailbox just added or removed): waited for. Only old: answered from what is known, read again behind it
    (the version grows when something changed, and the page asks for what is new). No mailbox, or only mailboxes with trouble, is
    known too: the page is not held for a whole refresh at every request."""
    if not _state["at"]:
        await asyncio.shield(_refresh_in_background())
    elif time.monotonic() - _state["at"] > FRESH_S:
        _refresh_in_background()


def _inbox_unread(data: dict[str, Any]) -> int:
    return int((data.get("counts") or {}).get(data.get("inbox") or "INBOX", {}).get("unseen") or 0)


def _letter_id(account: str, folder: str, uid: Any) -> str:
    return json.dumps([account, folder, str(uid)])


def _epoch(date: str | None) -> int:
    """The Date header as seconds. Headers in the wild are often not by the book (a comment after the zone, "GMT+3", a date
    without a weekday, an ISO date): each such form is read, so no letter falls to the bottom of the list as "1970"."""
    text = re.sub(r"\([^)]*\)", " ", str(date or "")).strip()
    zone = re.sub(r"\b(?:GMT|UTC)([+-])(\d{1,2})(?::?(\d{2}))?\b", lambda m: "%s%02d%s" % (m.group(1), int(m.group(2)), m.group(3) or "00"), text)
    for candidate in (zone, text):
        try:
            return int(parsedate_to_datetime(candidate).timestamp())
        except (TypeError, ValueError, OverflowError, IndexError):
            pass
    try:
        from datetime import datetime, timezone

        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp())
    except ValueError:
        return 0


def _uid_of(letter_id: str) -> int:
    try:
        return int(json.loads(letter_id)[2])
    except (ValueError, IndexError, TypeError):
        return 0


def _who(value: str | None) -> str:
    name, address = parseaddr(value or "")
    return name or address or (value or "")


def _fail(exc: Exception) -> JSONResponse:
    log_event("engine", "mail_page_request_failed", error=str(exc)[:200])
    if str(exc).startswith("Not logged in"):
        # never a tool's wording on the page: the person is told what to do (code "signin" for the page's own words)
        return JSONResponse({"error": "Sign in to RoCat to see your mail.", "code": "signin"}, status_code=401)
    return JSONResponse({"error": str(exc)[:300]}, status_code=502)


@router.get("/status")
async def status() -> Any:
    # Asked every few seconds by the toolbar: answers from what is known and looks again behind it.
    mail_compose.ensure_worker()
    if not _state["at"] or time.monotonic() - _state["at"] > FRESH_S:
        _refresh_in_background()
    return {"accounts": len(_state["accounts"]), "version": _state["version"], "loading": _state.get("loading"),
            "unread": sum(_inbox_unread(d) for d in _state["counts"].values()), **mail_compose.outbox_counts()}


@router.post("/check")
async def check(request: Request) -> Any:
    """{"account"?}: the page's "check the mail now" -- one mailbox or all of them read from their servers now, answered when
    that is done; the page then asks for the letters that came."""
    try:
        raw = await request.body()
        account = str((json.loads(raw) if raw else {}).get("account") or "").lower()
        if account:
            await _check_one(account)
        else:
            await asyncio.shield(_refresh_in_background())
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True, "version": _state["version"], "problem": _state["problems"].get(account) if account else None}


async def _check_one(address: str) -> None:
    """One mailbox's folders and counts now, its news told as the whole refresh tells them; its trouble shown beside it."""
    if address not in _state["accounts"]:
        raise ValueError("No such mailbox")
    before = _state["counts"].get(address)
    try:
        data = await retrying(lambda: _look_one(address), address)
    except Exception as exc:  # noqa: BLE001
        problem = str(exc)[:200] or "The mail server did not answer in time"
        if _state["problems"].get(address) != problem:
            _state["problems"][address] = problem
            _state["version"] += 1
        raise
    try:
        await mail_news.look(address, data, before)
    except Exception as exc:  # noqa: BLE001 -- notifications never stop the page
        log_event("engine", "mail_news_failed", address=address, error=str(exc)[:200])
    if data != before or address in _state["problems"]:
        _state["counts"][address] = data
        _state["problems"].pop(address, None)
        _state["version"] += 1
    _keep_state()


async def _look_one(address: str) -> dict[str, Any]:
    return await asyncio.wait_for(_server("email:listFolders", await _creds(address), counts=True), ACCOUNT_WAIT_S)


@router.get("/accounts")
async def accounts() -> Any:
    try:
        await _fresh()
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    known = mail_compose.identities()
    _state["names"] = {a: v.get("name", "") for a, v in known.items()}
    return {"accounts": [{"id": a, "address": a, "color": COLORS[i % len(COLORS)], "name": known.get(a, {}).get("name", ""),
                          "signature": known.get(a, {}).get("signature", ""), "aliases": known.get(a, {}).get("aliases", [])} for i, a in enumerate(_ordered(_state["accounts"]))],
            "problems": _state["problems"]}


@router.get("/order")
async def order_get() -> Any:
    return _order()


@router.post("/order")
async def order_set(request: Request) -> Any:
    """{"accounts": [...]} and/or {"folders": {account: [...]}}: what the person dragged. Kept on this computer."""
    try:
        body, kept = await request.json(), _order()
        if isinstance(body.get("accounts"), list):
            kept["accounts"] = [str(a).lower() for a in body["accounts"]]
        for account, names in (body.get("folders") or {}).items():
            kept["folders"][str(account).lower()] = [str(n) for n in names]
        _order_path().write_text(json.dumps(kept), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


@router.get("/folders")
async def folders() -> Any:
    try:
        await _fresh()
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    out = []
    for account, data in _state["counts"].items():
        roles = {data.get(key): role for key, role in ROLES if data.get(key)}
        for name in data.get("folders") or []:
            out.append({"account": account, "name": name, "title": (data.get("names") or {}).get(name, name),
                        "role": roles.get(name, ""), "unread": int((data.get("counts") or {}).get(name, {}).get("unseen") or 0)})
    return {"folders": out}


@router.post("/letters")
async def letters(request: Request) -> Any:
    """{"query": {account, folder, words, limit, cursor}} -> {"letters", "cursor"}. No account: every inbox together.
    "cursor" ({account: uid}) is empty on the first page and asks for the next one when sent back.
    {"cached": true}: the first page as it was last read, from this computer, without asking a server -- {"letters": null}
    when the view was never read here (or it is a search). Every first page read from the servers is kept for that."""
    query = (await request.json()).get("query") or {}
    cursor = query.get("cursor") or {}
    if query.get("cached"):
        return _kept_letters(query)
    first = not cursor and not str(query.get("words") or "").strip()
    try:
        await _fresh()
        if query.get("account"):
            places = [(query["account"], query.get("folder") or "INBOX")]
        else:
            places = [(a, d.get("inbox") or "INBOX") for a, d in _state["counts"].items()]
        if cursor:
            places = [p for p in places if p[0] in cursor]
        found, following, errors = [], {}, []

        async def one(account: str, folder: str) -> None:
            extra: dict[str, Any] = {"folder": folder, "limit": min(int(query.get("limit") or 100), 200), "preview": True}
            if str(query.get("words") or "").strip():
                extra["query"] = str(query["words"]).strip()
            if cursor.get(account):
                extra["beforeUid"] = cursor[account]
            if (query.get("newer") or {}).get(account):     # only the letters that came after the newest one the page has
                extra["afterUid"] = query["newer"][account]
            try:
                creds = await _creds(account)
                page = await _server("email:listMessages", creds, **extra)
            except Exception as exc:  # noqa: BLE001 -- the other mailboxes are still shown
                errors.append(exc)
                return
            if page.get("nextBeforeUid"):
                following[account] = page["nextBeforeUid"]
            ledger = mail_reports.load(WORKSPACE_DIR)
            mine: list[dict[str, Any]] = []
            for m in page.get("messages") or []:
                flags = m.get("flags") or []
                entry = ledger.get(mail_reports.key_of(account, folder, m)) or {}
                mine.append({
                    "id": _letter_id(account, folder, m.get("uid")), "from": _who(m.get("from")),
                    "subject": m.get("subject") or "", "date": _epoch(m.get("received") or m.get("date")), "snippet": m.get("preview") or "",
                    "seen": "\\Seen" in flags or email_plugin._is_pop3(creds),          # POP3 keeps no read marks
                    "important": bool(entry.get("important") and not entry.get("feedback")),
                    "address": parseaddr(m.get("from") or "")[1].lower(),
                })
            found.extend(mine)
            if first:
                _keep_list(account, folder, mine, query, page.get("nextBeforeUid"))

        await asyncio.gather(*(one(*p) for p in places))
        if errors and not found:
            raise errors[0]
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    # newest first by the time each letter came (the server's "received"; the Date header only when it is missing: a sender may
    # write any date there, spam dated years ahead would stay on top); letters of one mailbox with equal or unreadable dates keep the order of their uids (a bigger uid came later)
    found.sort(key=lambda m: (m["date"], _uid_of(m["id"])), reverse=True)
    # The senders of the letters the person is shown go into their notebook (the mailbox itself is not a contact).
    asyncio.ensure_future(contacts_plugin.upsert_contacts_from_emails(
        [("" if m["from"].lower() == m["address"] else m["from"], m["address"]) for m in found if m.get("address")],
        exclude=set(_state["counts"])))
    return {"letters": found, "cursor": following}


def _keep_list(account: str, folder: str, mine: list[dict[str, Any]], query: dict[str, Any], following: Any) -> None:
    """A first page read from the server goes to this computer; the letters after the newest one go on top of the kept page."""
    try:
        if (query.get("newer") or {}).get(account):
            mail_cache.add_to_list(account, folder, mine)
        else:
            mail_cache.put_list(account, folder, mine, {account: following} if following else {})
    except OSError as exc:
        log_event("engine", "mail_cache_write_failed", error=str(exc)[:200])


def _kept_letters(query: dict[str, Any]) -> dict[str, Any]:
    if query.get("cursor") or str(query.get("words") or "").strip():
        return {"letters": None, "cursor": {}}
    if query.get("account"):
        places = [(str(query["account"]).lower(), query.get("folder") or "INBOX")]
    else:
        places = [(a, d.get("inbox") or "INBOX") for a, d in _state["counts"].items()]
    found, following, any_kept = [], {}, False
    for account, folder in places:
        kept = mail_cache.get_list(account, folder)
        if kept is None:
            continue
        any_kept = True
        found.extend(kept["letters"])
        following.update(kept.get("cursor") or {})
    if not any_kept:
        return {"letters": None, "cursor": {}}
    found.sort(key=lambda m: (m.get("date") or 0, _uid_of(m.get("id") or "")), reverse=True)
    return {"letters": found, "cursor": following, "cached": True}


@router.post("/letter")
async def letter(request: Request) -> Any:
    """One letter. A letter read once is kept on this computer and given from there (a letter's text never changes on the
    server: a uid in a folder is always the same letter)."""
    try:
        letter_id = (await request.json())["letter"]
        account, folder, uid = json.loads(letter_id)
        kept = mail_cache.get_body(letter_id)
        if kept is not None:
            return kept
        m = await _server("email:getMessage", await _creds(account), folder=folder, uid=int(uid) if uid.isdigit() else uid)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    name, address = parseaddr(m.get("from") or "")
    asyncio.ensure_future(contacts_plugin.upsert_contacts_from_emails(
        getaddresses([m.get("from") or "", m.get("to") or "", m.get("cc") or ""]), exclude={account}))
    answer = {
        "id": _letter_id(account, folder, uid), "from": name or address, "address": address, "to": m.get("to") or "",
        "subject": m.get("subject") or "", "date": _epoch(m.get("date")), "html": m.get("html"), "text": m.get("text"),
        "files": [{"name": a.get("filename"), "type": a.get("contentType"), "size": a.get("size") or 0, "index": a.get("index")}
                  for a in m.get("attachments") or []],
    }
    try:
        mail_cache.put_body(letter_id, answer)
    except OSError as exc:
        log_event("engine", "mail_cache_write_failed", error=str(exc)[:200])
    return answer


@router.post("/mark")
async def mark(request: Request) -> Any:
    try:
        body = await request.json()
        account, folder, uid = json.loads(body["letter"])
        creds = await _creds(account)
        if not email_plugin._is_pop3(creds):
            await _server("email:markFlag", creds, folder=folder, uid=int(uid),
                          flag={"seen": "\\Seen"}[body["flag"]], set=bool(body["on"]))
            mail_cache.mark([body["letter"]], bool(body["on"]))
            from app.mail_compose import _refresh_behind

            _refresh_behind(account)       # this mailbox's counts only, behind the answer
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


def _setup(found: dict[str, Any], address: str) -> dict[str, Any]:
    """email_discover's flat answer -> the page's two server rows."""
    pop = "popHost" in found and "imapHost" not in found
    prefix = "pop" if pop else "imap"
    port = found.get(f"{prefix}Port") or (995 if pop else 993)
    return {
        "incoming": {"kind": "pop3" if pop else "imap", "host": found.get(f"{prefix}Host", ""), "port": port,
                     "security": found.get(f"{prefix}Security", "tls"), "user": found.get("user") or address},
        "outgoing": {"kind": "smtp", "host": found.get("smtpHost", ""), "port": found.get("smtpPort") or 465,
                     "security": "starttls" if found.get("smtpPort") == 587 else "tls", "user": address},
    }


@router.post("/find")
async def find(request: Request) -> Any:
    address = str((await request.json()).get("address") or "").strip()
    try:
        found = json.loads((await email_plugin.email_discover({"address": address}, None))["text"])
    except Exception as exc:  # noqa: BLE001
        web = WEB_MAILS.get(address.rsplit("@", 1)[-1].lower())
        if not web:
            return _fail(exc)
        found = {}
    return {**_setup(found, address), "web": WEB_MAILS.get(address.rsplit("@", 1)[-1].lower())}


class _Body:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value

    async def json(self) -> dict[str, Any]:
        return self.value


def _kept_setup(kept: dict[str, Any], address: str) -> dict[str, Any]:
    """A mailbox's kept credentials -> the page's two server rows (the password is never given out)."""
    pop = bool(kept.get("popHost")) and not kept.get("imapHost")
    prefix = "pop" if pop else "imap"
    port = int(kept.get(f"{prefix}Port") or (995 if pop else 993))
    smtp_port = int(kept.get("smtpPort") or 465)
    user = kept.get("user") or address
    return {
        "incoming": {"kind": "pop3" if pop else "imap", "host": kept.get(f"{prefix}Host", ""), "port": port,
                     "security": kept.get(f"{prefix}Security") or ("tls" if port in (993, 995) else "starttls"), "user": user},
        "outgoing": {"kind": "smtp", "host": kept.get("smtpHost", ""), "port": smtp_port,
                     "security": "tls" if smtp_port == 465 else "starttls", "user": user},
    }


@router.post("/account")
async def account(request: Request) -> Any:
    """The servers and login of a mailbox on the page, for its edit form: what is kept here or in its vault note."""
    address = str((await request.json()).get("id") or "").strip().lower()
    try:
        kept = await _creds(address)
    except Exception as exc:  # noqa: BLE001 -- no password kept: the form is empty and asks for everything
        if not _has_no_credentials(exc):
            return _fail(exc)
        return {"address": address, "hasPassword": False, **_setup({}, address)}
    return {"address": address, "hasPassword": bool(kept.get("password")), **_kept_setup(kept, address)}


@router.post("/add")
async def add(request: Request) -> Any:
    """Adds a mailbox, or changes one already on the page (its edit form): without a new password the kept one is used."""
    body = await request.json()
    address = str(body.get("address") or "").strip().lower()
    setup = body.get("setup") or {}
    incoming, outgoing = setup.get("incoming") or {}, setup.get("outgoing") or {}
    password = str(body.get("password") or "")
    if not password and "@" in address:
        try:
            password = str((await _creds(address)).get("password") or "")
        except Exception:  # noqa: BLE001 -- nothing kept: the password is asked for below
            password = ""
    if "@" not in address or not password or not incoming.get("host"):
        return JSONResponse({"error": "the address, the password and the incoming server are needed"}, status_code=400)
    prefix = "pop" if incoming.get("kind") == "pop3" else "imap"
    creds: dict[str, Any] = {
        "address": address, "password": password, f"{prefix}Host": incoming["host"], f"{prefix}Port": int(incoming["port"]),
        "smtpHost": outgoing.get("host"), "smtpPort": int(outgoing.get("port") or 465),
    }
    if incoming.get("security") == "starttls":
        creds[f"{prefix}Security"] = "starttls"
    if incoming.get("user") and str(incoming["user"]).lower() != address:
        creds["user"] = incoming["user"]
    try:
        await _server("email:listFolders", creds)          # signs in; what works is kept
        if not body.get("edit"):                           # a mailbox changed in its edit form keeps its place and its role
            _set_hidden(address, False)
            _watch(address, True)
        if body.get("name"):
            kept = mail_compose.identities().get(address, {})
            await mail_compose.identity(_Body({"id": address, "name": body["name"], "signature": kept.get("signature", "")}))
        _state["at"] = 0.0
        await _fresh()
    except Exception as exc:  # noqa: BLE001 -- the reason goes back to the page, the password never does
        return _fail(exc)
    return {"ok": True}


NEW_MAILBOX_DOMAIN = "navlink.net"


@router.post("/create")
async def create(request: Request) -> Any:
    """Creates a NEW mailbox on navlink.net for an account that has none (RoCat's "continue without an account", 2026-12-19): the
    same provisioning Caroline uses for her own mailbox. It does not add it to the page: /find and /add do, as for any mailbox."""
    from app.plugins import ratatosk_own_account

    body = await request.json()
    address, password = str(body.get("address") or "").strip().lower(), str(body.get("password") or "")
    local, _, domain = address.partition("@")
    if not local or domain != NEW_MAILBOX_DOMAIN or len(password) < 8:
        return JSONResponse({"error": f"an address on {NEW_MAILBOX_DOMAIN} and a password of at least 8 characters are needed"}, status_code=400)
    ok, error = await ratatosk_own_account._create_mailbox(address, password)
    if not ok:
        log_event("mail", "mailbox_create_failed", address=address, error=str(error)[:200])
        return JSONResponse({"error": error or "the mailbox was not created"}, status_code=502)
    log_event("mail", "mailbox_created", address=address)
    return {"ok": True}


@router.post("/remove")
async def remove(request: Request) -> Any:
    """Takes a mailbox off this computer's page. The vault note with its password stays: it is the person's."""
    try:
        address = str((await request.json())["id"]).lower()
        _set_hidden(address, True)
        _watch(address, False)
        mail_cache.forget_account(address)
        _state["at"] = 0.0
        await _fresh()
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


async def _refresh_one(address: str) -> None:
    """Folders and counts of one mailbox again (after its folder changed); the others are not asked."""
    _state["counts"][address] = await _server("email:listFolders", await _creds(address), counts=True)
    _keep_state()


async def _own_folder(body: dict[str, Any]) -> tuple[str, str]:
    """(address, folder) of a folder the person may change: the special ones (inbox, sent, drafts, trash, junk) stay."""
    address, folder = str(body["account"]).lower(), str(body["folder"])
    data = _state["counts"].get(address) or {}
    special = {data.get(key) for key, _ in ROLES if data.get(key)} | {"INBOX"}
    if folder in special:
        raise ValueError("This folder is one of the mailbox's own and stays")
    if folder not in (data.get("folders") or []):
        raise ValueError("No such folder")
    return address, folder


@router.post("/folder-delete")
async def folder_delete(request: Request) -> Any:
    """{account, folder}: deletes the folder on the server with the letters in it."""
    try:
        address, folder = await _own_folder(await request.json())
        await _server("email:deleteFolder", await _creds(address), path=folder)
        mail_cache.forget_folder(address, folder)
        await _refresh_one(address)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


@router.post("/folder-rename")
async def folder_rename(request: Request) -> Any:
    """{account, folder, to}: renames the folder on the server."""
    try:
        body = await request.json()
        address, folder = await _own_folder(body)
        new = str(body["to"]).strip()
        if not new or new == folder:
            raise ValueError("The new name is empty or the same")
        await _server("email:renameFolder", await _creds(address), path=folder, newPath=new)
        mail_cache.forget_folder(address, folder)
        await _refresh_one(address)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return {"ok": True}


from app import mail_compose  # noqa: E402 -- its routes join this router


from app import mail_news  # noqa: E402
from app import mail_extra  # noqa: E402
