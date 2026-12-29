"""email -- Caroline's own mailbox tools, backed by Camerlengo's email:* v2
API (see d:/REPO/reforce/API/Api2EmailCommands.py) rather than any local
IMAP/SMTP client. Camerlengo does the actual IMAP/SMTP work but stores
NOTHING itself (2026-09-10, per explicit instruction: it's a stateless
RESTful API, no server-side account table, ever) -- every operation below
takes the full mailbox credentials (password/imapHost/...) as ordinary
required parameters, passed straight through to Camerlengo on every call.

Per explicit instruction (2026-09-10) there was deliberately no credential
storage here -- the model found and saved credentials itself, as Notes.
Changed per explicit instruction (2026-10-22): the tools now keep them
themselves, locally, in the Notes vault note and in memory, and fill them
in for a call that names only the address -- see email_credentials.py.

Every command still requires a Camerlengo session (`auth: user_role`) --
that identifies the CALLER for abuse-prevention/logging, unrelated to
which mailbox credentials are being operated on. One exception, confirmed
live 2026-09-16: email_send's own email:send command predates the rest of
this file (the newer multi-account IMAP surface added 2026-09-09) and is
still on the OLDER `auth: scope` model, grouped with sms:send -- it needs
EMAIL_SERVICE_KEY passed alongside session, not session alone. See
EMAIL_SERVICE_KEY's own comment for the incident this fixes.

Bug fix (2026-09-10): a real send failed 3/3 tries with a confusing SMTP/TLS
error. Root cause: Camerlengo silently reused the IMAP host as the SMTP host
whenever smtpServer was omitted (fixed server-side too, in
Api2EmailCommands.py -- it now rejects a missing smtpServer explicitly
instead of guessing wrong). On this side: the tool's own params were named
imapServer/smtpServer while the actual credential notes already in use
store imapHost/smtpHost -- not a naming confusion the model needs help
with (it maps synonyms fine), but renamed to match anyway, on the theory
that removing an unnecessary translation step removes one more place a
field can silently get dropped. The instructions below now say explicitly:
fill in EVERY field this tool asks for, matching by MEANING against
whatever a credential source actually calls it (imapHost/imap_host/"IMAP
server"/etc. are all the same field) -- never skip one just because a
source's exact wording doesn't match this tool's own parameter name.
"""

from __future__ import annotations

import asyncio
import base64
from email.utils import getaddresses
from pathlib import Path
import json
import re
from typing import Any

from app import action_ledger
from app.plugins import email_credentials
from app.plugins.contacts_plugin import upsert_contacts_from_emails
from app.plugins.loader import Plugin, PluginTool
from app.plugins.sw_api import SessionManager, call_v2
from app.policies import follow_explicit_parameters_instruction, fresh_mail_check_instruction, notes_folder_fallback_instruction, read_content_not_headers_instruction

_sessions = SessionManager()

# Bug fix (2026-09-16), confirmed live ("Что за ошибка revoked key?"):
# email:send (unlike the rest of this file's email:* commands) is one of
# the ORIGINAL, pre-existing Camerlengo email commands (grouped with
# sms:send under `auth: scope` in reforce's own docs/api/commands.md, NOT
# the newer `auth: user_role` multi-account IMAP surface added 2026-09-09
# that every other function below actually uses) -- it needs a scoped
# service key IN ADDITION TO session, the same shape sms_plugin.py's own
# SMS_SERVICE_KEY already provides for sms:send. This file never sent one
# at all (confirmed via git history: email:send was written fresh
# directly in this Python port, never carried over from anywhere that
# already had a key) -- every single send was failing unconditionally,
# for every mailbox, with Camerlengo's own generic "Missing, unknown,
# expired or revoked key" error (matches "missing" here, not an actual
# revocation). Granted a real email:send scope to the existing
# "caroline-email-provisioning" key (reforce's key_scopes table, id 20 --
# previously scoped only to email:create) rather than mint a whole new
# credential for the same feature area.
from app.sw_service_keys_local import EMAIL_SERVICE_KEY  # noqa: E402
from app.workspace_dir import WORKSPACE_DIR  # noqa: E402

_ACCOUNT_PARAM_NOTE = (
    " A mailbox that has worked before needs only its `address`: the saved password and servers are "
    "filled in automatically. A new one needs them all; they are saved once a call with them works."
)


def _with_saved_credentials(handler: Any) -> Any:
    """Fills a call's missing mailbox credentials from what is kept, and keeps
    the ones a call just proved to work -- see email_credentials.py. On the
    module-level functions themselves, so email_batch_plugin's workers get it too."""
    async def wrapped(args: dict[str, Any], rp: Any) -> dict[str, Any]:
        args = await email_credentials.fill(args)
        result = await handler(args, rp)
        email_credentials.remember_after_success(args)
        return result

    wrapped.__name__ = handler.__name__
    wrapped.__doc__ = handler.__doc__
    return wrapped


def _creds_kwargs(args: dict[str, Any]) -> dict[str, Any]:
    """Tool-facing param names are imapHost/smtpHost (renamed 2026-09-10,
    see this plugin's own module docstring) -- translated to Camerlengo's
    existing wire field names (imapServer/smtpServer) here, at the one
    boundary that needs to know both, so Camerlengo's own API contract
    doesn't have to change."""
    kwargs: dict[str, Any] = {"address": args["address"], "password": args["password"]}
    if _is_pop3(args):
        kwargs.update({"protocol": "pop3", "popServer": args["popHost"]})
        names = ("popPort", "popSecurity", "user")
    else:
        kwargs["imapServer"] = args["imapHost"]
        names = ("imapPort", "imapSecurity", "user")
    for name in names:
        if args.get(name) not in (None, ""):
            kwargs[name] = args[name]
    if args.get("smtpHost"):
        kwargs["smtpServer"] = args["smtpHost"]
    if args.get("smtpPort") is not None:
        kwargs["smtpPort"] = args["smtpPort"]
    return kwargs


def _is_pop3(args: dict[str, Any]) -> bool:
    return bool(args.get("popHost")) and not args.get("imapHost")


def _uids(args: dict[str, Any]) -> list[Any]:
    """The letters a call is about: `uids`, or the single `uid`."""
    many = args.get("uids") or ([args["uid"]] if args.get("uid") not in (None, "") else [])
    if not many:
        raise ValueError("pass `uid`, or `uids` for several letters")
    return many


def _need_letter(args: dict[str, Any], tool: str) -> None:
    """A call about one letter says what it needs and where to get it (2026-12-22: email_get_message without `uid` failed
    with a bare "'uid'")."""
    missing = [name for name in ("folder", "uid") if args.get(name) in (None, "")]
    if missing:
        raise ValueError(
            f"{tool} needs {' and '.join(f'`{m}`' for m in missing)} of the letter: take the letter's `uid` from "
            "email_list_messages (or email_read_range / email_list_messages_batch) of that mailbox, and `folder` from "
            "the same listing (e.g. \"INBOX\")."
        )


def _target(uids: list[Any]) -> dict[str, Any]:
    return {"uid": uids[0]} if len(uids) == 1 else {"uids": uids}


@_with_saved_credentials
async def email_list_folders(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    async def do(session: str) -> Any:
        extra = {"counts": True} if args.get("counts") else {}
        result = await call_v2("email:listFolders", session=session, **extra, **_creds_kwargs(args))
        return {k: v for k, v in result.items() if k not in (".status", ".msgid")}

    data = await _sessions.with_session(do)
    return {"text": json.dumps(data, indent=2, ensure_ascii=False)}


# tool parameter -> email:listMessages parameter
_LIST_FILTERS = {
    "sender": "from", "to": "to", "subject": "subject", "text": "text", "seen": "seen", "flagged": "flagged",
    "unflagged": "unflagged", "answered": "answered", "unanswered": "unanswered", "hasAttachments": "hasAttachments",
    "largerThan": "largerThan", "smallerThan": "smallerThan", "beforeUid": "beforeUid", "preview": "preview",
}


@_with_saved_credentials
async def email_list_messages(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    async def do(session: str) -> Any:
        extra: dict[str, Any] = {"session": session, "folder": args.get("folder") or "INBOX", **_creds_kwargs(args)}
        if args.get("limit") is not None:
            extra["limit"] = args["limit"]
        if args.get("unseenOnly") is not None:
            extra["unseenOnly"] = bool(args["unseenOnly"])
        if args.get("query"):
            extra["query"] = args["query"]
        if args.get("sinceIso"):
            extra["sinceDate"] = args["sinceIso"]
        if args.get("untilIso"):
            extra["untilDate"] = args["untilIso"]
        for name, wire in _LIST_FILTERS.items():
            if args.get(name) not in (None, ""):
                extra[wire] = args[name]
        result = await call_v2("email:listMessages", **extra)
        return result.get("messages") or []

    messages = await _sessions.with_session(do)
    for message in messages if isinstance(messages, list) else []:
        # What Caroline herself wrote to this sender / in this thread, from the action log (2026-11-04).
        if isinstance(message, dict) and (mark := action_ledger.short_mark_for_mail(WORKSPACE_DIR, message.get("from"), message.get("subject"))):
            message["action_log"] = mark
    if isinstance(messages, list):
        try:
            from app import mail_reports

            folder = args.get("folder") or "INBOX"
            await mail_reports.annotate(WORKSPACE_DIR, args["address"], folder, messages)
            # Important letters still waiting for the owner's reaction come with every listing of their folder, even
            # when the window or the unread filter left them out (2026-12-02): they are reported until he reacts. Not
            # with a search (`query`): that is a question about something else.
            if not args.get("query"):
                for waiting in mail_reports.awaiting_reaction(
                        WORKSPACE_DIR, args["address"], folder, {m.get("uid") for m in messages if isinstance(m, dict)}):
                    messages.append({**waiting, "awaitingReaction": True})
        except Exception as exc:  # noqa: BLE001 -- the list itself must still come back
            from app.logging_setup import log_event

            log_event("plugin:email", "mail_report_annotate_failed", error=str(exc)[:200])
    return {"text": json.dumps(messages, indent=2, ensure_ascii=False)}


async def email_latest_uid(address: str, password: str, imap_host: str | None, folder: str = "INBOX", query: str | None = None,
                           creds: dict[str, Any] | None = None) -> int | None:
    """Per explicit instruction (2026-10-12): the reply-expected auto-
    checker's own email probe (chat_session.py's _reply_watch_tick) needs
    to know whether NEW mail has landed in a mailbox since a message was
    sent, on a 5/15-minute cadence -- too fine-grained for IMAP's own
    SINCE search (day granularity only, see Api2EmailCommands.py's
    before_date/since_date). UIDs are monotonically increasing per folder
    (RFC 3501), so "highest UID now > the UID captured right after
    sending" is a simple, exact "something new arrived" check with no
    date parsing at all. Internal helper, not a model-facing tool -- same
    credentials shape as every other function here, called directly with
    plain arguments rather than through the args-dict tool contract."""
    async def do(session: str) -> Any:
        asked = {"query": query} if query else {}
        if creds and _is_pop3(creds):
            # POP3 names its letters with strings in no order: how many there are (or match) is what grows with new mail.
            result = await call_v2("email:listMessages", session=session, limit=1000,
                                   **_creds_kwargs({**creds, "address": address, "password": password}), **asked)
            return result.get("total") if result.get("total") is not None else len(result.get("messages") or [])
        other = {k: creds[k] for k in ("imapPort", "imapSecurity", "user") if creds and creds.get(k) not in (None, "")}
        result = await call_v2(
            "email:listMessages", session=session, folder=folder, limit=1,
            address=address, password=password, imapServer=imap_host, **other, **asked,
        )
        messages = result.get("messages") or []
        return int(messages[0]["uid"]) if messages else None

    return await _sessions.with_session(do)


# Bug fix (2026-10-16), confirmed live: email_read_range's own batch fetch (which calls this
# function as its worker, see email_batch_plugin.py) returned a handful of messages' FULL,
# untruncated bodies in one tool response -- one long thread was enough to overflow the
# conversation's context even after auto-compaction, archiving the session as unrecoverable.
# Same failure shape as the 41-image/~48.5MB incident files_plugin.py/pdf_pages.py already
# document and fixed for images/PDFs -- this plugin never got that same treatment. Fixed the
# same way: truncate with a continuation offset instead of returning the whole body.
# EMAIL_BODY_MAX_CHARS reuses the number already established for the same "a long text is cut
# with a note" pattern elsewhere in this codebase (apps/microagents/settings.py's
# MEMORY_NOTES_MAX_TEXT_CHARS), not a new, separately-chosen constant.
EMAIL_BODY_MAX_CHARS = 20_000


def _truncate_body(data: dict[str, Any], body_offset: int) -> None:
    """Mutates data in place: each of "text"/"html", if present and longer than
    EMAIL_BODY_MAX_CHARS from body_offset, is cut to that window and a
    continuation note is appended to "text" (the one field the model actually
    reads as prose) -- same shape as files_plugin.py's read_document_pages
    "N more pages beyond this range -- call again with page_start=N"."""
    # A block ends at a paragraph or sentence (in HTML at a tag), never inside a word (owner's order 2026-12-29).
    from app.context_cap import block_end

    for field in ("text", "html"):
        value = data.get(field)
        if not isinstance(value, str):
            continue
        total = len(value)
        window = value[body_offset:block_end(value, body_offset, EMAIL_BODY_MAX_CHARS, markup=field == "html")]
        if body_offset + len(window) < total:
            data[field] = window
            if field == "text":
                shown_end = body_offset + len(window)
                data["text"] += (
                    f"\n\n[... body truncated: showing characters {body_offset}-{shown_end} of {total} total -- "
                    f"call email_get_message again with bodyOffset={shown_end} to continue reading ...]"
                )
        elif body_offset:
            data[field] = window


async def _calendar_parts(args: dict[str, Any], message: dict[str, Any]) -> str:
    """Invitations, cancellations and answers attached to a letter, put into the owner's calendar (app/invitations.py)."""
    from app import invitations

    async def download(index: int) -> bytes:
        result = await _sessions.with_session(lambda session: call_v2(
            "email:downloadAttachment", session=session, folder=args["folder"], uid=args["uid"],
            attachmentIndex=index, **_creds_kwargs(args)))
        return base64.b64decode(result["content"])

    return await invitations.read_letter(WORKSPACE_DIR, str(args.get("address") or ""), message, download)


@_with_saved_credentials
async def email_calendar_parts(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """Not a tool: the mail watch's look into a new letter for an invitation or an answer to one."""
    message = await _sessions.with_session(lambda session: call_v2(
        "email:getMessage", session=session, folder=args["folder"], uid=args["uid"], **_creds_kwargs(args)))
    return {"text": await _calendar_parts(args, message)}


@_with_saved_credentials
async def email_get_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    _need_letter(args, "email_get_message")
    async def do(session: str) -> Any:
        result = await call_v2("email:getMessage", session=session, folder=args["folder"], uid=args["uid"], **_creds_kwargs(args))
        return {k: v for k, v in result.items() if k not in (".status", ".msgid")}

    data = await _sessions.with_session(do)
    # Per explicit instruction (2026-10-13): save every sender/addressee on a message Caroline
    # actually reads -- see upsert_contacts_from_emails' own docstring. "from"/"to" here are
    # already flattened "Name <addr>, addr2" display strings (Api2EmailCommands.py's own
    # _address_text), the exact shape email.utils.getaddresses is for. Excludes the mailbox
    # being read -- it's the owner's own account, not a new contact. Fire-and-forget: never
    # worth delaying the read over this.
    pairs = getaddresses([data.get("from") or "", data.get("to") or ""])
    asyncio.ensure_future(upsert_contacts_from_emails(pairs, exclude={args.get("address") or ""}))
    _truncate_body(data, int(args.get("bodyOffset") or 0))
    text = json.dumps(data, indent=2, ensure_ascii=False)
    from app import email_thread
    mailbox = str(args.get("address") or "").lower()
    if mailbox and mailbox in email_thread.addresses(data.get("from")):
        # A letter sent FROM this mailbox (2026-11-27: the owner's own answer, written on his phone, was taken for a letter
        # "of unknown origin to investigate"): who wrote it, by code -- Caroline, or the owner himself without her.
        ledger = action_ledger.recent(WORKSPACE_DIR, 24.0 * 365)
        text += f"\n\n[Author of this letter: {email_thread.author_of(data, mailbox, ledger)}.]"
    # What Caroline herself wrote to this sender / in this thread, from the action log (2026-11-04): by code, at the moment of reading.
    elif note := action_ledger.note_for_mail(WORKSPACE_DIR, data.get("from"), data.get("subject")):
        text += "\n\n" + note
    if _SUBJECT_QUERY.match(str(data.get("subject") or "")) or action_ledger.sent_to(WORKSPACE_DIR, data.get("from"), data.get("subject")):
        text += ("\n\n[This letter is part of a correspondence. Before you report on it or answer it, read the whole "
                 f"correspondence: email_get_thread(address, folder=\"{args['folder']}\", uid={args['uid']}). The letters "
                 "before it and after it change what it means.]")
    # Owner's order (2026-11-20): a significant date in a letter becomes a reminder by itself (app/auto_reminders.py).
    from app import auto_reminders
    from app.session_context import get_tab_id
    # An HTML-only letter has no "text" (2026-11-27: only its subject and sender were judged, and the agreement in it
    # set no reminder), so its own words are taken out of whatever form it came in.
    auto_reminders.consider_in_background(
        email_thread.letter_for_reminders(data), f"a letter in the mailbox {args.get('address') or ''}", get_tab_id())
    text += await _calendar_parts(args, data)
    return {"text": text}


THREAD_PAGE_CHARS = EMAIL_BODY_MAX_CHARS
_ALL_MATCHES = 100_000  # listMessages' own default is 20; a thread is read whole, so every match is asked for


@_with_saved_credentials
async def email_get_thread(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """The whole correspondence a letter belongs to (app/email_thread.py has the why): the inbox and Sent searched by the
    subject, kept when the subject key and the other side match, read in full, oldest first, each with its author."""
    _need_letter(args, "email_get_thread")
    from app import email_thread

    mailbox = str(args.get("address") or "")

    async def do(session: str) -> Any:
        creds = _creds_kwargs(args)
        start = await call_v2("email:getMessage", session=session, folder=args["folder"], uid=args["uid"], **creds)
        key = email_thread.subject_key(start.get("subject"))
        people = email_thread.addresses(start.get("from")) | email_thread.addresses(start.get("to")) | email_thread.addresses(start.get("cc"))
        counterparts = {a for a in people if a != mailbox.lower()}
        folders = await call_v2("email:listFolders", session=session, **creds)
        names = [f for f in (folders.get("inbox") or "INBOX", folders.get("sent"), args["folder"]) if f]
        query = _SUBJECT_QUERY.sub("", str(start.get("subject") or "")).strip() or str(start.get("subject") or "")
        found: dict[tuple[str, str], dict[str, Any]] = {}
        for folder in dict.fromkeys(names):
            listed = await call_v2("email:listMessages", session=session, folder=folder, query=query, limit=_ALL_MATCHES, **creds)
            for head in listed.get("messages") or []:
                if email_thread.subject_key(head.get("subject")) != key:
                    continue
                uid = str(head.get("uid"))
                if (folder, uid) in found:
                    continue
                full = await call_v2("email:getMessage", session=session, folder=folder, uid=uid, **creds)
                full = {k: v for k, v in full.items() if k not in (".status", ".msgid")}
                full.update({"folder": folder, "uid": uid})
                if email_thread.same_thread(full, key, counterparts):
                    found[(folder, uid)] = full
        return list(found.values())

    letters = await _sessions.with_session(do)
    letters.sort(key=email_thread.message_ms)
    ledger = action_ledger.recent(WORKSPACE_DIR, 24.0 * 365)
    begin = max(0, int(args.get("fromLetter") or 1) - 1)
    if not letters:
        return {"text": "No letters of this correspondence were found (not even the one asked for)."}
    body, next_index = email_thread.render(letters, mailbox, ledger, begin, THREAD_PAGE_CHARS)
    # An agreement spans letters (who takes whom, where, when): the reminders are judged from the correspondence too.
    from app import auto_reminders
    from app.session_context import get_tab_id
    auto_reminders.consider_in_background(
        email_thread.thread_for_reminders(letters), f"a correspondence in the mailbox {mailbox}", get_tab_id())
    head = (f"The correspondence \"{letters[-1].get('subject') or ''}\" in {mailbox}: {len(letters)} letters from the inbox "
            "and Sent, oldest first. Each letter shows only its own text (the quoted earlier letters are cut). The LAST "
            "letter is where the correspondence stands now: answer and report from it, read in the light of the ones before.\n\n")
    tail = (f"\n\n[... letters {next_index + 1}-{len(letters)} are not shown yet -- call email_get_thread again with "
            f"fromLetter={next_index + 1} to read them; the newest letters are at the end ...]") if next_index >= 0 else ""
    return {"text": head + body + tail}


_SUBJECT_QUERY = re.compile(r"^\s*((re|fw|fwd|aw|sv|antw|ответ|пересл)(\[\d+\])?\s*:\s*)+", re.IGNORECASE)


def _uid_messages(args: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"uid": u} for u in (args.get("uids") or [])]


@_with_saved_credentials
async def email_reported(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """Call after telling the owner about letters: the ledger notes it, and letters that are not important are marked read."""
    from app import mail_reports

    folder = args.get("folder") or "INBOX"
    messages = _uid_messages(args)
    if not messages:
        return {"text": 'email_reported needs "uids".', "is_error": True}
    to_mark = mail_reports.record_reported(WORKSPACE_DIR, args["address"], folder, messages)
    for m in [] if _is_pop3(args) else to_mark:          # POP3 keeps no read marks
        await _sessions.with_session(lambda session, uid=m["uid"]: call_v2(
            "email:markFlag", session=session, folder=folder, uid=uid, flag="\\Seen", set=True, **_creds_kwargs(args)))
    kept = len(messages) - len(to_mark)
    return {"text": f"Noted {len(messages)} letter(s) as reported; {len(to_mark)} marked read" + (f", {kept} important one(s) left unread until the owner reacts." if kept else ".")}


@_with_saved_credentials
async def email_feedback(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """Call when the owner reacted to important letters (answered, decided, said it is dealt with): they are marked read."""
    from app import mail_reports

    folder = args.get("folder") or "INBOX"
    messages = _uid_messages(args)
    if not messages:
        return {"text": 'email_feedback needs "uids".', "is_error": True}
    mail_reports.record_feedback(WORKSPACE_DIR, args["address"], folder, messages)
    for m in [] if _is_pop3(args) else messages:
        await _sessions.with_session(lambda session, uid=m["uid"]: call_v2(
            "email:markFlag", session=session, folder=folder, uid=uid, flag="\\Seen", set=True, **_creds_kwargs(args)))
    return {"text": f"Marked {len(messages)} letter(s) read: the owner has reacted to them."}


@_with_saved_credentials
async def email_mark(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _is_pop3(args):
        raise ValueError("a POP3 mailbox keeps no marks")
    uids = _uids(args)
    if args.get("flag") in ("\\Seen", "\\Seen", "Seen") and args.get("set"):
        from app import mail_reports

        for uid in uids:
            if reason := mail_reports.blocks_read_mark(WORKSPACE_DIR, args["address"], args["folder"], uid):
                return {"text": reason, "is_error": True}
    await _sessions.with_session(lambda session: call_v2(
        "email:markFlag", session=session, folder=args["folder"], **_target(uids),
        flag=args["flag"], set=bool(args["set"]), **_creds_kwargs(args),
    ))
    return {"text": f'{"Added" if args["set"] else "Removed"} flag {args["flag"]} on uid {", ".join(map(str, uids))} in {args["folder"]}.'}


@_with_saved_credentials
async def email_move(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _is_pop3(args):
        raise ValueError("a POP3 mailbox has no folders to move letters between")
    uids = _uids(args)
    await _sessions.with_session(lambda session: call_v2(
        "email:moveMessage", session=session, folder=args["folder"], **_target(uids),
        destFolder=args["destFolder"], **_creds_kwargs(args),
    ))
    return {"text": f'Moved uid {", ".join(map(str, uids))} from {args["folder"]} to {args["destFolder"]}.'}


@_with_saved_credentials
async def email_delete(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    uids = _uids(args)
    await _sessions.with_session(lambda session: call_v2(
        "email:deleteMessage", session=session, folder=args["folder"], **_target(uids), **_creds_kwargs(args),
    ))
    return {"text": f'Deleted uid {", ".join(map(str, uids))} from {args["folder"]}.'}


@_with_saved_credentials
async def email_create_folder(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    await _sessions.with_session(lambda session: call_v2("email:createFolder", session=session, path=args["path"], **_creds_kwargs(args)))
    return {"text": f'Created folder "{args["path"]}".'}


@_with_saved_credentials
async def email_delete_folder(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    await _sessions.with_session(lambda session: call_v2("email:deleteFolder", session=session, path=args["path"], **_creds_kwargs(args)))
    return {"text": f'Deleted folder "{args["path"]}".'}


@_with_saved_credentials
async def email_download_attachment(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    _need_letter(args, "email_download_attachment")
    async def do(session: str) -> Any:
        return await call_v2(
            "email:downloadAttachment", session=session, folder=args["folder"], uid=args["uid"],
            attachmentIndex=args["attachmentIndex"], **_creds_kwargs(args),
        )

    result = await _sessions.with_session(do)
    content_b64 = result.get("content")
    if not isinstance(content_b64, str):
        raise RuntimeError(f'Attachment {args["attachmentIndex"]} on uid {args["uid"]} had no content.')
    data = base64.b64decode(content_b64)
    Path(args["savePath"]).write_bytes(data)
    return {"text": f'Downloaded {len(data)} byte(s) ("{result.get("filename")}") to "{args["savePath"]}".'}


_HEADER_INJECTION_RE = re.compile(r"[\r\n\x00]")
_HTML_ENTITY_RE = re.compile(r"&(?:lt|gt|amp|quot|#39|nbsp);", re.IGNORECASE)


def _validate_header_value(value: Any, field_name: str) -> None:
    """Raises ValueError before email_send does anything else if `value` (a
    from/to/cc/bcc address or display name) can't safely become a raw
    RFC 5322 header value.

    Per explicit instruction (2026-10-17), after a real mistake: this same
    check was first added to Camerlengo's own shared EmailBasics.py::send()
    -- wrong, since Camerlengo is universal across every product on that
    backend, and this need is Caroline's alone (see
    feedback_never_change_camerlengo_without_extreme_necessity in memory).
    Reverted there, added here instead, client-side, before the call ever
    reaches Camerlengo. Two checks, both at preparation time:
      - CRLF/NUL: the classic header-injection vector -- a newline inside a
        header value lets its content start new, attacker-controlled
        headers (or an extra recipient) that were never part of the real
        address.
      - A literal HTML entity (&lt;, &gt;, &amp;, ...): a from/to/cc/bcc
        header is never HTML-escaped content -- seeing one here means an
        upstream HTML-escaping step (e.g. the model composing the "html"
        body) also touched a field it was never meant to, silently
        corrupting the address the header actually carries."""
    if not isinstance(value, str):
        return
    if _HEADER_INJECTION_RE.search(value):
        raise ValueError(f'"{field_name}" contains a newline or NUL character, which is not a valid email header value: {value!r}')
    entity = _HTML_ENTITY_RE.search(value)
    if entity:
        raise ValueError(f'"{field_name}" contains an HTML entity ({entity.group(0)!r}) -- an email header is not HTML-escaped content: {value!r}')


def _address_strings(value: Any) -> Any:
    """to/cc/bcc as the plain address strings email:send takes. A model also
    passes them as {"email": ..., "name": ...} objects (seen on the sw test box,
    2026-10-22: two sends failed on the server with "sequence item 0: expected
    str instance, dict found") -- turned into "Name <email>" here."""
    if value is None:
        return None
    out = []
    for one in (value if isinstance(value, list) else [value]):
        if isinstance(one, dict):
            addr = str(one.get("email") or one.get("address") or "").strip()
            name = str(one.get("name") or "").strip()
            one = f"{name} <{addr}>" if name and addr else addr
        if isinstance(one, str) and one.strip():
            out.append(one.strip())
    return out


def _validate_addresses(value: Any, field_name: str) -> None:
    """`value` is either one address/display-name string or a list of them
    -- validates every string it actually contains."""
    if value is None:
        return
    for one in (value if isinstance(value, list) else [value]):
        _validate_header_value(one, field_name)


_RE_PREFIX = re.compile(r"^\s*(re|ответ|aw|sv|antw)\s*:", re.IGNORECASE)


def _first_value(data: dict[str, Any], *names: str) -> Any:
    lowered = {str(k).lower().replace("-", "").replace("_", ""): v for k, v in data.items()}
    for name in names:
        value = lowered.get(name.lower().replace("-", "").replace("_", ""))
        if value not in (None, "", [], {}):
            return value
    return None


def reply_fields(original: dict[str, Any], own_address: str, reply_all: bool) -> dict[str, Any]:
    """Who, what subject and which thread a reply to `original` (an email:getMessage result) has to carry."""
    subject = str(original.get("subject") or "").strip()
    sender = _first_value(original, "replyTo") or original.get("from") or ""
    to = [addr for _, addr in getaddresses([sender if isinstance(sender, str) else ", ".join(sender)]) if addr]
    fields: dict[str, Any] = {"to": to, "subject": subject if _RE_PREFIX.match(subject) else f"Re: {subject}".strip()}
    if reply_all:
        own = (own_address or "").lower()
        others = getaddresses([str(original.get("to") or ""), str(original.get("cc") or "")])
        fields["cc"] = [addr for _, addr in others if addr and addr.lower() != own and addr not in to]
    message_id = _first_value(original, "messageId", "message_id", "messageid")
    if message_id:
        message_id = str(message_id).strip()
        fields["inReplyTo"] = message_id
        earlier = _first_value(original, "references")
        refs = earlier if isinstance(earlier, list) else str(earlier or "").split()
        fields["references"] = [*refs, message_id] if message_id not in refs else refs
    return fields


@_with_saved_credentials
async def _fetch_original(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _sessions.with_session(lambda session: call_v2(
        "email:getMessage", session=session, folder=args["folder"], uid=args["uid"], **_creds_kwargs(args),
    ))


async def email_send_reply(args: dict[str, Any], rp: Any) -> dict[str, Any]:
    """A reply to one message: the addressee, the "Re:" subject and the thread (In-Reply-To/References) come from the
    original, which is read first -- the reply is written knowing what it answers (2026-10-26: a reply went out in the
    wrong thread, under the subject of another conversation, drafted without the question it answered being opened).
    `args` is changed in place on purpose: what dispatch() records about a finished send is this same dict."""
    if not args.get("folder") or args.get("uid") is None:
        raise ValueError("email_send_reply needs folder and uid: the message you are answering.")
    original = await _fetch_original({k: v for k, v in args.items() if k in (*_CREDENTIAL_PARAMS, "folder", "uid")}, rp)
    fields = reply_fields(original, args.get("address") or "", bool(args.get("replyAll")))
    if args.get("to"):
        fields["to"] = _address_strings(args["to"])
    if not fields["to"]:
        raise ValueError("The original message has no sender address to reply to; pass `to` yourself.")
    args.update({k: v for k, v in fields.items() if k != "cc" or not args.get("cc")})
    send_args = {k: v for k, v in args.items() if k not in ("folder", "uid", "replyAll")}
    send_args["_reply_ok"] = True
    result = await email_send(send_args, rp)
    if not fields.get("inReplyTo"):
        result["text"] += " (The original carried no Message-Id, so the reply is matched by subject only.)"
    return result


@_with_saved_credentials
async def email_send(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _RE_PREFIX.match(str(args.get("subject") or "")) and not args.get("inReplyTo") and not args.get("_reply_ok"):
        raise ValueError(
            'A subject starting with "Re:" means an answer to a message, and an answer has to be tied to that message: '
            "use email_send_reply (folder + uid of the message you are answering; it takes the addressee, the subject and "
            "the thread from the original). For a NEW message, write a subject that does not start with \"Re:\"."
        )
    # One owner of each item (app/agent_claims.py): a reply takes the mail it answers, so a standing agent and the
    # main flow never both answer it.
    from app.agent_claims import claim_mail_reply
    held = claim_mail_reply(args.get("inReplyTo"))
    if held:
        raise ValueError(held)
    args = {**args, **{k: _address_strings(args.get(k)) for k in ("to", "cc", "bcc") if args.get(k) is not None}}
    _validate_addresses(args.get("from"), "from")
    _validate_addresses(args.get("to"), "to")
    _validate_addresses(args.get("cc"), "cc")
    _validate_addresses(args.get("bcc"), "bcc")

    async def do(session: str) -> Any:
        extra: dict[str, Any] = {
            "key": EMAIL_SERVICE_KEY, "session": session, "to": args["to"], "subject": args["subject"],
            "text": args.get("text") or "",
        }
        if args.get("address"):
            extra.update(_creds_kwargs(args))
        if args.get("from"):
            extra["from"] = args["from"]
        if args.get("html"):
            extra["html"] = True
            extra["text"] = args["html"]
            if args.get("text"):
                extra["plainText"] = args["text"]
        if args.get("cc"):
            extra["cc"] = args["cc"]
        if args.get("bcc"):
            extra["bcc"] = args["bcc"]
        if args.get("inlineImages"):
            extra["inlineImages"] = args["inlineImages"]
        if args.get("inReplyTo"):
            extra["inReplyTo"] = args["inReplyTo"]
        if args.get("references"):
            extra["references"] = args["references"]
        if args.get("attachments"):
            extra["attachments"] = _wire_attachments(args["attachments"])
        return await call_v2("email:send", **extra)

    result = await _sessions.with_session(do)
    from app import invitations
    invitations.on_sent(WORKSPACE_DIR, args.get("attachments"))
    # Per explicit instruction (2026-10-13): save every actual recipient of a message Caroline
    # sends -- see upsert_contacts_from_emails' own docstring. to/cc/bcc are model-supplied
    # strings, either bare addresses or "Name <addr>" -- getaddresses handles both. Excludes the
    # mailbox sent FROM (the owner's/Caroline's own account, never a new contact) and the no_reply
    # relay identity used when no mailbox credentials were given.
    pairs = getaddresses([*args["to"], *(args.get("cc") or []), *(args.get("bcc") or [])])
    own_addresses = {args.get("address") or "", args.get("from") or "", "no_reply@partners.solutions"}
    asyncio.ensure_future(upsert_contacts_from_emails(pairs, exclude=own_addresses))
    sent_note = f'Saved a copy to Sent.' if result.get("savedToSentFolder") else "Not saved to Sent (no address/credentials given, or no Sent folder)."
    return {"text": f'Sent to {", ".join(args["to"])} (subject: "{args["subject"]}"). Message-Id: {result.get("messageId")}. {sent_note}'}


async def email_discover(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """The servers of an address, found by the server: the domain's own autoconfig, Mozilla's database, the ports."""
    result = await _sessions.with_session(lambda session: call_v2("email:discover", session=session, address=args["address"]))
    settings = result.get("settings") or {}
    flat: dict[str, Any] = {}
    for kind, prefix in (("imap", "imap"), ("pop3", "pop"), ("smtp", "smtp")):
        if server := settings.get(kind):
            flat[f"{prefix}Host"], flat[f"{prefix}Port"] = server["host"], server["port"]
            if prefix != "smtp" and server.get("security") != "tls":
                flat[f"{prefix}Security"] = server.get("security")
            if prefix != "smtp" and str(server.get("user") or "").lower() != str(args["address"]).lower():
                flat["user"] = server.get("user")
    return {"text": json.dumps(flat, indent=2, ensure_ascii=False)}


@_with_saved_credentials
async def email_save_draft(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _is_pop3(args):
        raise ValueError("a POP3 mailbox has no drafts folder on the server")
    extra: dict[str, Any] = {k: _address_strings(args[k]) for k in ("to", "cc", "bcc") if args.get(k) is not None}
    for name in ("folder", "subject", "text", "html", "inReplyTo", "references", "replaceUid", "from"):
        if args.get(name) not in (None, ""):
            extra[name] = args[name]
    if args.get("attachments"):
        extra["attachments"] = _wire_attachments(args["attachments"])
    result = await _sessions.with_session(lambda session: call_v2(
        "email:saveDraft", session=session, **extra, **_creds_kwargs(args)))
    return {"text": f'Draft saved in "{result.get("folder")}", uid {result.get("uid")}.'}


@_with_saved_credentials
async def email_wait_for_new_mail(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _is_pop3(args):
        raise ValueError("a POP3 mailbox cannot announce new mail: list it again later")
    extra = {k: args[k] for k in ("folder", "sinceUid", "seconds") if args.get(k) not in (None, "")}
    result = await _sessions.with_session(lambda session: call_v2(
        "email:waitForNews", session=session, **extra, **_creds_kwargs(args)))
    return {"text": json.dumps({"news": result.get("news"), "latestUid": result.get("latestUid")})}


def _wire_attachments(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for a in items:
        p = Path(a["path"])
        out.append({
            "filename": a.get("filename") or p.name,
            "content": base64.b64encode(p.read_bytes()).decode("ascii"),
            "content_type": a.get("contentType") or "application/octet-stream",
        })
    return out


def _credentials_convention_instruction() -> str:
    return (
        "These tools keep each mailbox's credentials themselves (2026-10-22): once a call with a mailbox's "
        "password and servers has worked, they are saved -- locally, as a note in Notes and in memory -- and "
        "any later call that gives only that mailbox's `address` gets them filled in. So for a mailbox used "
        "before, just pass the address. For a new one, pass everything the user gave you; you do not need "
        "to save it yourself. Only when a call answers that no credentials are saved for the address, look "
        'for them yourself: the Notes vault note is titled exactly "vault:email:<address>" (e.g. '
        '"vault:email:kostia.khait@gmail.com") in folder "Caroline:Vault", its text after the title being a '
        'single-line JSON object: {"password": "...", "imapHost": "...", "imapPort": 993, "smtpHost": "...", '
        '"smtpPort": 587}. If it is genuinely not there, see the note below on searching every folder before '
        "concluding no credentials exist -- an OLDER note for the same mailbox can still be sitting in a "
        "since-renamed folder; failing that, ask the user.\n\n"
        "Fill in EVERY field this tool asks for -- match a saved note's (or the user's own) fields to this "
        "tool's parameters BY MEANING, not by requiring an identical spelling: \"imapHost\"/\"imap_host\"/\"IMAP "
        "server\" are all the same thing as this tool's imapHost parameter, and likewise for smtpHost. Never "
        "skip a field just because a source you're reading happened to phrase it differently, and never treat "
        "smtpHost as skippable or assume it equals imapHost -- real providers almost always use two DIFFERENT "
        "hosts for IMAP vs. SMTP (e.g. Gmail: imap.gmail.com vs. smtp.gmail.com); omitting or guessing it wrong "
        "breaks sending with a confusing low-level error instead of a clear one.\n\n"
        "Servers you do not know are found by email_discover, do not guess them and do not ask the user for them "
        "first. A mailbox that only speaks POP3 is given by popHost (and popPort) INSTEAD of imapHost: it has one "
        "folder and no read marks -- listing, reading, attachments, sending and deleting work."
    )


def _check_sent_mail_too_instruction() -> str:
    return (
        "When checking mail for anything that looks like it needs a reply or action, check the Sent folder too, "
        "not just the inbox -- an incoming message that looks unanswered may already have a reply sitting in "
        "Sent that just hasn't been seen/marked from the other end yet. Don't flag or nudge about something as "
        "needing attention, or re-raise it as unresolved, without first checking whether it was already answered. "
        'This applies per-thread/subject, not as a blanket "read all of Sent every time" -- check Sent for the '
        "specific thing you're about to flag before flagging it.\n"
        "The Sent folder is not always called \"Sent\": on Gmail it is \"[Gmail]/Sent Mail\" (a search in \"Sent\" "
        "there finds nothing and proves nothing). Call email_list_folders for the mailbox and use the folder it "
        "shows as sent mail; if you could not open that folder, say you could not check, never say nothing was "
        "sent. Search it by the thread's subject (without the Re:/RE: prefix) AND by the other party's address, "
        "over the whole thread, not only the latest day. A reply the owner sent himself, from a phone or another "
        "program, is in that folder and not in your own action log.\n"
        "Before writing who asked or said what in a thread (\"X asked whether...\"), look at the From header "
        "of the very message you attribute it to. A question the owner put in his own letter is the owner's, even "
        "when the next message in the thread is from the person he asked. Quote what the other party actually "
        "wrote; do not fill in what you assume she meant, and do not add emotion or tone (rudeness, urgency) "
        "that the letter does not contain."
    )


def _mail_report_rules_instruction() -> str:
    return (
        "What to report from the mailbox is decided by each letter's `report` field in email_list_messages, never by the "
        "read/unread flag (a letter read on the phone or by the owner is still reported if you have not reported it). "
        "reportCode \"new\": an important letter not reported yet: report it. \"repeat\": an important letter the owner "
        "has not reacted to: report it again -- in EVERY report until the owner reacts, however old it is. For both, "
        "say in the report that you consider the letter important and are therefore waiting for the owner's reaction. "
        "\"skip\": not important (mailings, promotions, routine notices): do not report it at all, not even as a count "
        "or a list of senders. \"done\": do not mention it. A listing also carries the folder's important letters "
        "still waiting for a reaction that fell outside its window (awaitingReaction: true): they belong in the report "
        "too. List recent mail, not only unseenOnly, when checking for what to report. After a report call "
        "email_reported(address, folder, uids) with the uids of the letters you reported AND of the skipped ones: the "
        "skipped (not important) are marked read, important ones stay unread. When the owner reacts to an important "
        "letter in any way (answers it, decides, says it is dealt with, not important, or to stop reminding) call "
        "email_feedback, which marks it read and ends the reminders; email_mark refuses to mark an important letter "
        "read before that. What counts as important is judged for you, by the owner's own rules (standing "
        "instructions) first. In a report give the figures, dates, amounts and what they are for exactly as the letter "
        "states them: a sum the letter names for one purpose (a month's top-up, say) is never called the sum for another "
        "(renewal, say), and nothing is added to the letter that it does not say."
    )


def _mark_discussed_emails_read_instruction() -> str:
    return (
        "Once you've reported an email's content to the user or discussed it with them in the conversation, "
        "mark it as read (email_mark) if it was unread -- they've now seen it via you, so an unread badge on it "
        "is just noise. This applies to an email you summarized/read aloud in a briefing or digest, one you "
        "opened and described in answer to a question, and one whose content came up in back-and-forth "
        "discussion -- not to an email you merely listed by subject/sender without describing its content, and "
        "not to one the user hasn't actually seen discussed yet. When in doubt whether it's been meaningfully "
        "surfaced to the user, leave it unread rather than mark it."
    )


def _read_correspondence_whole_instruction() -> str:
    """Owner's complaint, 2026-11-27: "она начисто не хочет понимать, что письма взаимосвязаны"."""
    return (
        "Letters of one correspondence are connected: each one answers the ones before it. Whenever a letter belongs to a "
        "correspondence (a reply, a thread you or the owner wrote in, a new letter from someone you are in the middle of an "
        "exchange with), read the whole correspondence with email_get_thread before you report on it, draft an answer or "
        "send one -- never judge a single letter on its own. Report where the correspondence stands NOW, from its latest "
        "letter: what the other side last said or asked, what is settled, what is still open. If the owner answered "
        "himself in that correspondence (a letter from his mailbox that you did not send), that answer is his and it is "
        "part of where things stand: never treat it as a stranger's letter. Every letter of the correspondence that the "
        "owner has not seen yet is reported, not only the one you happened to open."
    )


def _usage_instructions() -> str:
    return "\n\n".join((
        _read_correspondence_whole_instruction(),
        _credentials_convention_instruction(),
        notes_folder_fallback_instruction(),
        read_content_not_headers_instruction(),
        fresh_mail_check_instruction(),
        _check_sent_mail_too_instruction(),
        _mail_report_rules_instruction(),
        follow_explicit_parameters_instruction(),
    ))


_CREDENTIAL_PARAMS = {
    "address": str, "password": str | None, "imapHost": str | None,
    "imapPort": int | None, "smtpHost": str | None, "smtpPort": int | None, "user": str | None,
    "imapSecurity": str | None, "popHost": str | None, "popPort": int | None, "popSecurity": str | None,
}


PLUGIN = Plugin(
    name="email",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "email_list_folders",
            "Lists every IMAP folder/mailbox for the given account (INBOX, Sent, Trash, custom folders, "
            "etc.), plus the best-guess special folders (inbox/sent/trash/drafts/spam)." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "counts": bool | None}, email_list_folders,
        ),
        PluginTool(
            "email_list_messages",
            "Lists lightweight message metadata (uid, from, subject, date, flags) for a folder, newest "
            "first. Use `query` for a simple subject/from/body substring search, `unseenOnly` to "
            "restrict to unread mail, or `sinceIso`/`untilIso` (ISO dates, e.g. \"2026-10-01\") for a "
            "[since, until) date interval (day granularity only -- IMAP has no finer filter). Need the "
            "actual content (to/from/cc/body/attachments), not just this metadata, for every message in "
            "a folder/date range? Use email_read_range instead of listing then fetching each uid one by "
            "one. Checking more than one mailbox or folder at once? Use email_list_messages_batch. The mail server "
            "filters for you: `sender`, `to`, `subject`, `text` (body), `seen`, `flagged`, `unflagged`, `answered`, "
            "`unanswered`, `hasAttachments`, `largerThan`/`smallerThan` (bytes), all applied together. `preview`: true "
            "adds each letter's first words and recipients. Next page: the same call with `beforeUid` = the last uid "
            "you got." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str | None, "limit": int | None, "unseenOnly": bool | None, "query": str | None, "sinceIso": str | None, "untilIso": str | None,
             "sender": str | None, "to": str | None, "subject": str | None, "text": str | None, "seen": bool | None,
             "flagged": bool | None, "unflagged": bool | None, "answered": bool | None, "unanswered": bool | None,
             "hasAttachments": bool | None, "largerThan": int | None, "smallerThan": int | None,
             "beforeUid": int | str | None, "preview": bool | None},
            email_list_messages,
        ),
        PluginTool(
            "email_get_message",
            "Fetches a single message's content (subject, from, to, cc, date, text/html body, "
            f"attachment list) by folder + uid. A body longer than {EMAIL_BODY_MAX_CHARS} characters "
            "comes back truncated with a note telling you how long it really is and what bodyOffset to "
            "call again with to keep reading -- never assume a truncated body IS the whole message." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str, "uid": int | str, "bodyOffset": int | None}, email_get_message,
        ),
        PluginTool(
            "email_get_thread",
            "Reads the WHOLE correspondence a letter belongs to: every letter of that thread from the inbox and from Sent "
            "(both sides, the owner's own answers too), oldest first, each with its own text only (quotes cut) and who "
            "wrote it -- the other side, you on the owner's instruction, or the owner himself without you. Give folder + "
            "uid of any one letter of the thread. Use it before you report on a letter that is part of a correspondence, "
            "and before you draft or send an answer in it: the latest letter is where things stand, and earlier letters "
            "change what it means. A long correspondence comes in pages: `fromLetter` (1-based) continues it." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str, "uid": int | str, "fromLetter": int | None}, email_get_thread,
        ),
        PluginTool(
            "email_reported",
            "Call right after telling the owner about letters of a mailbox: records them as reported (so they are not "
            "reported again) and marks the ones that are not important as read. Important ones stay unread until "
            "email_feedback." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str | None, "uids": list}, email_reported,
        ),
        PluginTool(
            "email_feedback",
            "Call when the owner reacted to important letters (answered, decided, said they are dealt with): marks them "
            "read and stops the reminders." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str | None, "uids": list}, email_feedback,
        ),
        PluginTool(
            "email_mark",
            'Adds or removes an IMAP flag on a message, e.g. flag:"\\\\Seen" set:true to mark read, or '
            'flag:"\\\\Flagged" for starring. Marking several messages at once (possibly across different '
            "mailboxes)? Use email_mark_batch instead." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str, "uid": int | str | None, "uids": list | None, "flag": str, "set": bool}, email_mark,
        ),
        PluginTool(
            "email_move",
            "Moves a message from one folder to another (e.g. archiving, filing into a project folder). "
            "Moving several messages at once? Use email_move_batch instead." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str, "uid": int | str | None, "uids": list | None, "destFolder": str}, email_move,
        ),
        PluginTool(
            "email_delete",
            "Deletes a message -- moves it to the account's Trash folder if one exists, otherwise flags "
            "\\Deleted and expunges it. Deleting several messages at once (a cleanup list, possibly across "
            "different mailboxes)? Use email_delete_batch instead." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str, "uid": int | str | None, "uids": list | None}, email_delete,
        ),
        PluginTool(
            "email_create_folder",
            'Creates an IMAP folder (mailbox). For a nested path (e.g. "Projects/Foo"), the parent folder '
            "usually needs to already exist." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "path": str}, email_create_folder,
        ),
        PluginTool(
            "email_delete_folder",
            "Deletes an IMAP folder (mailbox) and everything in it -- irreversible, there is no trash for "
            "the folder itself (only for messages moved out of it beforehand)." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "path": str}, email_delete_folder,
        ),
        PluginTool(
            "email_download_attachment",
            "Saves one attachment from a message to a local file path, by its index in email_get_message's "
            "attachment list." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str, "uid": int | str, "attachmentIndex": int, "savePath": str}, email_download_attachment,
        ),
        PluginTool(
            "email_send",
            "Sends a NEW email. An answer to a letter is never sent with this tool: use email_send_reply (folder + uid "
            "of the letter you answer). Sends via Camerlengo. To authenticate as one of YOUR OWN mailboxes (own SMTP creds, own "
            "From, a Sent-folder copy), pass ALL of address/password/imapHost/smtpHost together -- these are "
            "not independently optional, and smtpHost is NOT the same host as imapHost for real providers "
            "(e.g. Gmail: imap.gmail.com vs. smtp.gmail.com). For a mailbox that has worked before, `address` "
            "alone is enough: its saved password and servers are filled in. Omit ALL of "
            "them together to relay through the shared no_reply@partners.solutions identity instead (no "
            "mailbox authentication, no Sent-folder copy). Use `from` to set a different display From header "
            "while still authenticating as `address` -- double-check they match the identity you intend "
            "before sending. Sending several emails at once? Use email_send_batch instead.",
            {
                "address": str | None, "password": str | None, "imapHost": str | None,
                "imapPort": int | None, "smtpHost": str | None, "smtpPort": int | None,
                "to": list, "subject": str, "from": str | None,
                "text": str | None, "html": str | None, "cc": list | None, "bcc": list | None,
                "attachments": list | None, "inReplyTo": str | None, "references": list | None,
                "user": str | None, "imapSecurity": str | None, "popHost": str | None, "popPort": int | None,
                "popSecurity": str | None,
            }, email_send,
        ),
        PluginTool(
            "email_discover",
            "Finds the IMAP or POP3 and the SMTP server of a mail address (the domain's own settings, the public "
            "database of providers, the usual ports). Use it before connecting a new mailbox.",
            {"address": str}, email_discover,
        ),
        PluginTool(
            "email_save_draft",
            "Saves a letter being written in the mailbox's drafts folder, where the user's other mail programs see it "
            "too: nothing is sent. `replaceUid` replaces the earlier version of the same draft." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str | None, "to": list | None, "cc": list | None, "bcc": list | None,
             "subject": str | None, "text": str | None, "html": str | None, "attachments": list | None,
             "inReplyTo": str | None, "references": list | None, "replaceUid": int | None, "from": str | None},
            email_save_draft,
        ),
        PluginTool(
            "email_wait_for_new_mail",
            "Waits (at most 50 seconds) for the mail server to say that a folder changed, and answers at once when a "
            "letter arrives. `sinceUid`: the newest uid you know of. For a letter expected right now (a code, a "
            "confirmation)." + _ACCOUNT_PARAM_NOTE,
            {**_CREDENTIAL_PARAMS, "folder": str | None, "sinceUid": int | None, "seconds": int | None},
            email_wait_for_new_mail,
        ),
        PluginTool(
            "email_send_reply",
            "Sends an ANSWER to one message you have read: pass the message's `folder` and `uid` and what you want to say "
            "(`text` and/or `html`). The addressee (the sender, or everyone with replyAll), the \"Re:\" subject and the "
            "thread all come from the original, so the answer lands in its conversation. Use this, not email_send, for "
            "every reply -- email_send refuses a \"Re:\" subject that is not tied to a message. Read the message first "
            "(email_get_message) so you know what you are answering. `to` is only for sending the answer somewhere other "
            "than the sender. Same mailbox parameters and the same approval rules as email_send." + _ACCOUNT_PARAM_NOTE,
            {
                **_CREDENTIAL_PARAMS, "folder": str, "uid": int | str, "text": str | None, "html": str | None,
                "replyAll": bool | None, "to": list | None, "cc": list | None, "bcc": list | None,
                "from": str | None, "attachments": list | None,
            }, email_send_reply,
        ),
    ],
)
