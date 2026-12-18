"""contacts -- Caroline's address book. Built by analogy with notes_plugin.py
(see that file's own docstring) but talks the NEWER v2 protocol directly via
sw_api.py's own call_v2/SessionManager -- unlike Notes (a v1 "Plugins.py"
module predating v2 entirely), there's no separate older-protocol client to
maintain here, so this one file covers what notes_api.py + notes_plugin.py
together cover for Notes.

Searching, creating and updating go through the microagent address book on
the server (contact:find / contact:put, apps/microagents/AddressBook.py; see
docs/MICROAGENTS_PLAN.md, section 2.11): names are brought to their normal
form when written and when looked for, a search compares softly by meaning
-- any case, a diminutive, a transliteration, a swapped order, a person
described instead of named -- and the same person written again is merged
into their contact instead of becoming a second one. Those calls cost money
like memory does. Listing, reading, deleting and photos stay plain storage
calls.

Caroline is a PRIMARY user of this service, not just a passive UI backend --
see this module's own usage instructions below: every contact detail she
learns anywhere (email, SMS, conversation) gets written here unprompted, and
she checks here before ever asking the user for someone's contact info (the
concrete, tool-level expression of policies.py's self_sufficiency_instruction).
"""

from __future__ import annotations

import json
import secrets
import string
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.context_cap import cap_count, truncate
from app.logging_setup import log_event
from app.plugins.loader import Plugin, PluginTool
from app.plugins.sw_api import SessionManager, SwApiError, call_v2

_sessions = SessionManager()

_ID_ALPHABET = string.ascii_letters + string.digits
# Same effective ceiling as notes_plugin.py's MAX_ATTACHMENT_BYTES -- nginx
# caps the request body at 64MB, base64 inflates raw bytes by ~33%.
MAX_PHOTO_BYTES = 47 * 1024 * 1024


def _gen_id(length: int) -> str:
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(length))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _summarize(contact: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": contact["id"],
        "name": contact.get("name") or "",
        "company": contact.get("company") or "",
        "tags": contact.get("tags") or [],
        "emails": [e.get("value") for e in (contact.get("emails") or []) if e.get("value")],
        "phones": [p.get("value") for p in (contact.get("phones") or []) if p.get("value")],
        "updatedAt": contact.get("updatedAt"),
        "deleted": bool(contact.get("deleted")),
    }


# ---------------------------------------------------------------------------
# CRUD, mirroring notes_plugin.py's own shape over the contact: v2 commands.
# ---------------------------------------------------------------------------

async def _list_index(session: str) -> dict[str, dict[str, Any]]:
    result = await call_v2("contact:list", session=session)
    return (result or {}).get("contacts") or {}


async def list_contacts(session: str, tag: str | None = None, include_deleted: bool = False) -> list[dict[str, Any]]:
    index = await _list_index(session)
    entries = [
        {"id": cid, **c}
        for cid, c in index.items()
        if (include_deleted or not c.get("deleted"))
        and (tag is None or tag in (c.get("tags") or []))
    ]
    entries.sort(key=lambda e: (e.get("name") or "").lower())
    return entries


async def get_contact(session: str, contact_id: str) -> dict[str, Any]:
    result = await call_v2("contact:get", session=session, id=contact_id)
    contact = (result or {}).get("contact")
    if not contact:
        raise SwApiError(f'Contact "{contact_id}" not found.')
    return {"id": contact_id, **contact}


async def _save(session: str, contact_id: str, contact: dict[str, Any]) -> dict[str, Any]:
    result = await call_v2("contact:save", session=session, id=contact_id, contact=contact)
    if result and result.get("applied") is False:
        # A newer version is already stored server-side (CAS, see Api2ContactCommands.py's
        # own doc comment) -- surface the conflict instead of pretending the write took
        # effect, same discipline the backend itself documents.
        raise SwApiError(f'Contact "{contact_id}" was updated elsewhere since last read -- re-fetch and retry.')
    return {"id": contact_id, **contact}


async def create_contact(
    session: str, name: str, emails: list[dict[str, str]] | None = None, phones: list[dict[str, str]] | None = None,
    addresses: list[dict[str, str]] | None = None, company: str | None = None, title: str | None = None,
    birthday: str | None = None, notes: str | None = None, tags: list[str] | None = None,
) -> dict[str, Any]:
    contact_id = _gen_id(12)
    contact = {
        "name": name, "emails": emails or [], "phones": phones or [], "addresses": addresses or [],
        "company": company or "", "title": title or "", "birthday": birthday or "", "notes": notes or "",
        "tags": tags or [], "updatedAt": _now_ms(), "deleted": False,
    }
    return await _save(session, contact_id, contact)


async def update_contact(session: str, contact_id: str, **fields: Any) -> dict[str, Any]:
    current = await get_contact(session, contact_id)
    defined = {k: v for k, v in fields.items() if v is not None}
    contact = {**current, **defined, "updatedAt": _now_ms()}
    contact.pop("id", None)
    return await _save(session, contact_id, contact)


async def delete_contact(session: str, contact_id: str) -> dict[str, Any]:
    return await update_contact(session, contact_id, deleted=True)


# ---------------------------------------------------------------------------
# Photos -- same attachment shape Notes uses, keyed by contactId.
# ---------------------------------------------------------------------------

async def attach_photo(session: str, contact_id: str, local_file_path: str, original_name: str | None = None) -> dict[str, Any]:
    import base64
    p = Path(local_file_path)
    size = p.stat().st_size
    if size > MAX_PHOTO_BYTES:
        raise SwApiError(
            f"File is {size / 1024 / 1024:.1f}MB, which exceeds the ~{MAX_PHOTO_BYTES / 1024 / 1024:.0f}MB "
            "effective photo-attachment limit (base64 inflation over the 64MB request-body cap)."
        )
    data = p.read_bytes()
    filename = _gen_id(16)
    uploaded = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    await call_v2(
        "contact:saveAttachment", session=session, filename=filename,
        content=base64.b64encode(data).decode("ascii"), originalName=original_name or p.name,
        contactId=contact_id, uploaded=uploaded,
    )
    return {"filename": filename, "originalName": original_name or p.name, "uploaded": uploaded, "contactId": contact_id}


async def list_photos(session: str, contact_id: str | None = None) -> list[dict[str, Any]]:
    extra = {"contactId": contact_id} if contact_id else {}
    result = await call_v2("contact:listAttachments", session=session, **extra)
    return (result or {}).get("attachments") or []


async def download_photo(session: str, filename: str, save_path: str) -> int:
    import base64
    result = await call_v2("contact:readAttachment", session=session, filename=filename)
    content_b64 = (result or {}).get("content")
    if not isinstance(content_b64, str):
        raise SwApiError(f'Photo "{filename}" not found.')
    data = base64.b64decode(content_b64)
    Path(save_path).write_bytes(data)
    return len(data)


async def remove_photo(session: str, filename: str) -> None:
    await call_v2("contact:removeAttachment", session=session, filename=filename)


# ---------------------------------------------------------------------------
# Tool handlers.
# ---------------------------------------------------------------------------

_EMAIL_PHONE_SCHEMA = {"type": "array", "items": {"type": "object", "properties": {
    "type": {"type": "string", "description": "e.g. work/personal/mobile/home/other"},
    "value": {"type": "string"},
}, "required": ["value"]}}
_ADDRESS_SCHEMA = {"type": "array", "items": {"type": "object", "properties": {
    "type": {"type": "string", "description": "e.g. home/work/other"},
    "value": {"type": "string", "description": "freeform street/city/etc."},
}, "required": ["value"]}}


async def contact_list(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    entries = await _sessions.with_session(lambda s: list_contacts(s, tag=args.get("tag"), include_deleted=bool(args.get("includeDeleted"))))
    entries, cut = cap_count(entries)
    text = json.dumps([_summarize(e) for e in entries], indent=2, ensure_ascii=False)
    if cut:
        text += f"\n\n[... {cut} more contact(s) not shown; narrow with a tag or contact_search ...]"
    return {"text": text}


async def _address_book(command: str, doing: str, **params: Any) -> dict[str, Any]:
    """One microagent address-book command through the memory plugin's own
    helpers: the same key, turn id, money rules and reactions (the top-up
    window) as memory. Returns the service's reply, or a tool error."""
    from app.plugins import memory_plugin as memory
    refused = await memory._gate()
    if refused:
        return refused
    reply = await memory._memory(command, traceId=uuid.uuid4().hex, language=memory._language(), **params)
    if reply.get("status") == "queued":    # background work accepted by the server (contact:put with background)
        return reply
    reaction = await memory._react_to_status(reply)
    failure = memory._failure_text(reply, doing)
    if failure:
        return {"text": " ".join(filter(None, [failure, reaction])), "is_error": True}
    return reply


# Addresses the email autosave below already wrote, with the name it wrote them with (2026-11-05, token spend): each
# contact:put costs ~20 model calls on the server (the address book is searched by meaning), and the same senders came
# back with every mail read -- 98 puts in one hour of a mail sweep. An address already written under the same name is
# not written again; a new name for it still goes to the server, which merges it by meaning.
_AUTOSAVED_FILE = "contacts-autosaved.json"
_autosaved: dict[str, str] | None = None


def _autosaved_path() -> Path:
    from app.workspace_dir import WORKSPACE_DIR
    return Path(WORKSPACE_DIR) / _AUTOSAVED_FILE


def _load_autosaved() -> dict[str, str]:
    global _autosaved
    if _autosaved is None:
        try:
            loaded = json.loads(_autosaved_path().read_text(encoding="utf-8"))
            _autosaved = {str(k): str(v) for k, v in loaded.items()} if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            _autosaved = {}
    return _autosaved


def _remember_autosaved(address: str, name: str) -> None:
    known = _load_autosaved()
    known[address] = name
    try:
        path = _autosaved_path()
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log_event("plugin", "contacts_autosaved_write_failed", error=str(exc)[:200])


async def upsert_contacts_from_emails(pairs: list[tuple[str | None, str]], exclude: set[str] | None = None) -> None:
    """Per explicit instruction (2026-10-13): "Кэролайн должна сохранять в адресной книге
    емейлы всех адресатов и отправителей писем, которые отсылает или читает" -- a
    deterministic, tool-level enforcement of the SAME obligation _USAGE_INSTRUCTIONS already
    states for the model ("save or update it with contact_create/contact_update yourself,
    unprompted"), because relying on the model to always remember and act on that, turn after
    turn, isn't reliable (the same lesson as this session's permission.guard escalation fix --
    a standing instruction the model CAN ignore needs a deterministic backstop). Called by
    email_plugin.py's email_send/email_get_message, fire-and-forget, after a real send/read
    actually succeeds.

    Goes through the SAME paid contact:put microagent contact_create/contact_update already
    use (explicit instruction, same call): comparing by MEANING, not exact string, so "Vasya"
    and a later "Vasily Petrov" sharing one address merge into a single contact instead of
    becoming two -- cheap exact-match dedup can't do that. `exclude` is the mailbox's own
    address being sent-from/read (see call sites) -- the OWNER's/Caroline's own account
    showing up as a "recipient" or "sender" on their own mail is not a new contact to learn.

    Fire-and-forget by design: never worth failing (or even delaying) a real email send/read
    over this side-channel bookkeeping, so every failure is logged, never raised.

    Sent as background work ("background": true, 2026-11-22): the server queues it in its
    background pool and answers at once. A mail sweep sends dozens of these together; as live
    requests they once took every slot of the server's memory and 131 of them timed out."""
    exclude_lower = {e.strip().lower() for e in (exclude or set()) if e}
    seen: set[str] = set()
    for name, addr in pairs:
        addr = (addr or "").strip()
        if not addr or "@" not in addr:
            continue
        key = addr.lower()
        if key in exclude_lower or key in seen:
            continue
        seen.add(key)
        contact = {"name": (name or "").strip() or addr, "emails": [{"value": addr}]}
        known = _load_autosaved().get(key)
        if known is not None and (known == contact["name"] or contact["name"].lower() == key):
            continue
        try:
            reply = await _address_book("contact:put", "Saving a contact seen in email", contact=contact, background=True)
            if reply.get("is_error"):
                log_event("plugin", "contacts_email_autosave_failed", address=key, error=reply.get("text"))
            else:
                _remember_autosaved(key, contact["name"])
        except Exception as exc:  # noqa: BLE001 -- side-channel bookkeeping, must never raise into the caller
            log_event("plugin", "contacts_email_autosave_failed", address=key, error=str(exc))


async def contact_search(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    query = (args.get("query") or "").strip()
    if not query:
        return {"text": 'contact_search needs "query": who you are looking for.', "is_error": True}
    if args.get("tag"):
        query += f" (tag: {args['tag']})"
    reply = await _address_book("contact:find", "Searching the address book", query=query)
    if reply.get("is_error"):
        return reply
    contacts = (reply.get("output") or {}).get("contacts") or [] if reply.get("status") != "empty" else []
    if contacts:
        return {"text": json.dumps([_summarize(contact) for contact in contacts], indent=2, ensure_ascii=False)}
    # Not in the address book is not "no number": the owner's phones hold contacts and text messages too (2026-12-17: a
    # number written in a text exchange earlier the same day was reported as unknown until the owner insisted).
    elsewhere = _phone_traces(str(args["query"]).strip())
    if elsewhere:
        return {"text": f'No contact in the address book fits "{args["query"]}", but it appears on the owner\'s phones:\n'
                        + json.dumps(elsewhere, indent=2, ensure_ascii=False)}
    return {"text": f'No contact in the address book fits "{args["query"]}", and nothing in the contacts or text messages '
                    "kept from the owner's phones. Look in the dialogue and in memory before saying there is no number."}


def _phone_traces(query: str) -> dict[str, Any]:
    """Contacts of the owner's phones and the numbers of their text messages that mention the query."""
    from app.workspace_dir import WORKSPACE_DIR
    from app.plugins import companion_contacts_store, companion_sms_store

    found: dict[str, Any] = {}
    try:
        contacts = companion_contacts_store.search_contacts(companion_contacts_store.load_store(WORKSPACE_DIR), query)
        if contacts:
            found["phoneContacts"] = contacts[:10]
        messages = companion_sms_store.search_messages(companion_sms_store.load_store(WORKSPACE_DIR), query=query, limit=10)
        if messages:
            numbers = sorted({str(m.get("from")) for m in messages if m.get("from")})
            found["textMessages"] = {"numbersInThemSeenWithThisName": numbers,
                                     "latest": [{"number": m.get("from"), "date": m.get("date"), "type": m.get("type"),
                                                 "body": str(m.get("body") or "")[:160]} for m in messages[:3]]}
    except Exception as exc:  # noqa: BLE001 -- a trace that cannot be read is simply not offered
        log_event("plugin", "contact_search_phone_traces_failed", error=f"{type(exc).__name__}: {exc}"[:200])
    return found


async def contact_get(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    # Bug fix (2026-10-16, full-plugin context-overflow audit): the freeform "notes" field
    # has no cap -- lower risk than a note/email body (contact notes are usually short) but
    # still unbounded by design.
    contact = await _sessions.with_session(lambda s: get_contact(s, args["id"]))
    if isinstance(contact.get("notes"), str):
        contact["notes"], _note = truncate(contact["notes"])
    return {"text": json.dumps(contact, indent=2, ensure_ascii=False)}


_CONTACT_FIELDS = ("name", "emails", "phones", "addresses", "company", "title", "birthday", "notes", "tags")


def _put_result(reply: dict[str, Any]) -> dict[str, Any]:
    output = reply.get("output") or {}
    contact = output.get("contact") or {}
    summary = _summarize(contact) if contact else {}
    action = output.get("action")
    if action == "merged":
        lead = f'This person was already in the address book as "{contact.get("name")}" -- the new details were added to that contact.'
    elif action == "updated":
        lead = "Updated."
    else:
        lead = "Created."
    duplicates = output.get("possible_duplicates") or []
    if duplicates:
        names = ", ".join(f'"{entry.get("name")}" ({entry.get("id")})' for entry in duplicates)
        lead += (f" It may be the same person as {names}; it was not merged because that was not certain. Check, and "
                 "if it is, move the details over with contact_update and delete one of the two.")
    return {"text": lead + "\n" + json.dumps(summary, indent=2, ensure_ascii=False)}


async def contact_create(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    contact = {field: args.get(field) for field in _CONTACT_FIELDS if args.get(field) is not None}
    reply = await _address_book("contact:put", "Writing the contact", contact=contact)
    return reply if reply.get("is_error") else _put_result(reply)


async def contact_update(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    contact = {field: args.get(field) for field in _CONTACT_FIELDS if args.get(field) is not None}
    reply = await _address_book("contact:put", "Updating the contact", id=args["id"], contact=contact)
    return reply if reply.get("is_error") else _put_result(reply)


async def contact_delete(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    contact = await _sessions.with_session(lambda s: delete_contact(s, args["id"]))
    return {"text": json.dumps(_summarize(contact), indent=2, ensure_ascii=False)}


async def contact_attach_photo(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    entry = await _sessions.with_session(lambda s: attach_photo(s, args["contactId"], args["filePath"], args.get("originalName")))
    return {"text": json.dumps(entry, indent=2, ensure_ascii=False)}


async def contact_list_photos(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    entries = await _sessions.with_session(lambda s: list_photos(s, args.get("contactId")))
    return {"text": json.dumps(entries, indent=2, ensure_ascii=False)}


async def contact_download_photo(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    byte_count = await _sessions.with_session(lambda s: download_photo(s, args["filename"], args["savePath"]))
    return {"text": f'Downloaded {byte_count} byte(s) to "{args["savePath"]}".'}


async def contact_remove_photo(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    await _sessions.with_session(lambda s: remove_photo(s, args["filename"]))
    return {"text": f'Removed photo "{args["filename"]}".'}


# Per explicit instruction (2026-10-02): same not-hardcoded-into-every-prompt
# convention every other plugin follows -- this is the concrete, tool-level
# expression of policies.py's self_sufficiency_instruction for contacts
# specifically: Caroline is a PRIMARY user of this address book, not just a
# UI backend for the human. Two obligations, stated here (fetched on demand,
# the same way notes_plugin.py's own usage instructions already work),
# rather than ALWAYS_ON_INSTRUCTIONS, which would cost every single turn
# regardless of whether contacts ever come up:
_USAGE_INSTRUCTIONS = (
    "Whenever you learn ANY contact detail about a real person -- an email address, phone number, "
    "physical address, company/title, birthday, or anything else that would belong on a contact card -- "
    "and it isn't already recorded here (or is recorded but now stale/incomplete), save or update it with "
    "contact_create/contact_update yourself, unprompted. Don't wait to be asked, and don't just let it sit "
    "in conversation history where it'll be hard to find again. (Every sender/recipient of a message sent "
    "via email_send or opened via email_get_message is already saved here automatically -- no need to "
    "contact_create those yourself, just everyone else you learn about: SMS, other messengers, conversation.) "
    "Before asking the user for someone's "
    "contact info, ALWAYS check here first with contact_search/contact_get -- only ask if it's genuinely "
    "not here. Tags (e.g. \"family\", \"work\", \"bank\") are the organizing concept here, not folders -- "
    "apply the ones that fit, don't invent an elaborate taxonomy. Photos attach via contact_attach_photo, "
    "same local-file-path convention as notes_attach. Your OWNER'S OWN contact entry, if you create or find "
    "one, gets the tag \"self\" (create it if none exists and you learn their name/etc. -- a real person's "
    "assistant would have their own boss's own card too) -- keep its name/emails/phones in sync with the "
    "small owner_profile_get/owner_profile_set cache and \"Caroline:Profile\" Notes whenever any one of the "
    "three changes."
)


PLUGIN = Plugin(
    name="contacts",
    usage_instructions=_USAGE_INSTRUCTIONS,
    tools=[
        PluginTool(
            "contact_list",
            "Lists contacts, optionally filtered to one tag.",
            {"tag": str | None, "includeDeleted": bool | None}, contact_list,
        ),
        PluginTool(
            "contact_search",
            "Finds people (or organizations) in the address book by meaning, not by spelling: a name in any "
            "case, a diminutive (Оля, Костя), another script or transliteration (Olga Petrova), first and last "
            "name swapped, part of a name, a typo, or a description (\"the lawyer from Acme\"). Ask it the way "
            "you would ask a person. Optional \"tag\" narrows it. Check here BEFORE asking the user for "
            "someone's contact info. Costs a little, like memory.",
            {"query": str, "tag": str | None}, contact_search,
        ),
        PluginTool(
            "contact_get",
            "Fetches one contact's full record by id.",
            {"id": str}, contact_get,
        ),
        PluginTool(
            "contact_create",
            "Writes a contact. Save anything you learn about a real person here unprompted -- see this plugin's "
            "own usage instructions. Do not search first to avoid duplicates: if the same person is already in "
            "the book under any spelling, the new details are merged into their contact (nothing is lost) and "
            "the reply says so; when that is not certain, a new contact is made and the reply names the "
            "possible duplicate.",
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "emails": _EMAIL_PHONE_SCHEMA, "phones": _EMAIL_PHONE_SCHEMA, "addresses": _ADDRESS_SCHEMA,
                    "company": {"type": "string"}, "title": {"type": "string"},
                    "birthday": {"type": "string", "description": "YYYY-MM-DD"},
                    "notes": {"type": "string", "description": "freeform"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name"],
            },
            contact_create,
        ),
        PluginTool(
            "contact_update",
            "Updates the contact with this id. Only provided fields are changed; array fields (emails/phones/"
            "addresses/tags) are replaced wholesale, not merged -- to just ADD details about a person, "
            "contact_create merges them for you; use this to correct or remove something.",
            {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "emails": _EMAIL_PHONE_SCHEMA, "phones": _EMAIL_PHONE_SCHEMA, "addresses": _ADDRESS_SCHEMA,
                    "company": {"type": "string"}, "title": {"type": "string"},
                    "birthday": {"type": "string"}, "notes": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id"],
            },
            contact_update,
        ),
        PluginTool(
            "contact_delete",
            "Soft-deletes a contact (marks it deleted; it is never physically removed).",
            {"id": str}, contact_delete,
        ),
        PluginTool(
            "contact_attach_photo",
            "Uploads a local image file and attaches it to a contact as a photo. Effective size limit ~47MB.",
            {"contactId": str, "filePath": str, "originalName": str | None}, contact_attach_photo,
        ),
        PluginTool(
            "contact_list_photos",
            "Lists photo attachments, optionally filtered to one contact.",
            {"type": "object", "properties": {"contactId": {"type": "string"}}, "required": []}, contact_list_photos,
        ),
        PluginTool(
            "contact_download_photo",
            "Downloads a photo's raw bytes to a local file path -- the only way to fetch a photo's content.",
            {"filename": str, "savePath": str}, contact_download_photo,
        ),
        PluginTool(
            "contact_remove_photo",
            "Removes a photo from a contact.",
            {"filename": str}, contact_remove_photo,
        ),
    ],
)
