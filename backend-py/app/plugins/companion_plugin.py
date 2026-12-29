"""companion -- Caroline's side of the Android companion app (see the
caroline-android-companion plan). Lets Caroline send a real SMS from a
paired phone's own SIM, read that phone's SMS threads, and read its
contacts. All traffic goes through Camerlengo's session-scoped variable
store (companion_api.py) -- there is never a direct phone<->PC connection.

Multi-phone (explicit instruction, 2026-09-26): more than one phone can be
paired to the same account. Every tool that acts on/reads ONE phone takes
an optional `fromNumber` to pick which one; omitted, it auto-selects the
only paired phone, or fails with a clear message listing the paired
numbers if there's more than one (see _device_error_text). SMS threads and
contact lookups additionally support querying ALL paired phones at once
(the default for the list/search tools, each result tagged with its own
sourceNumber) since "read across every phone" is a meaningful, common
request on its own, not just a fallback. companion_list_phones lets
Caroline discover what's paired before deciding.

companion_sms_send and the contacts lookups are transactional and
two-phase (accept, then result -- see companion_api.py's own module
docstring for the full protocol) and NEVER give up on their own; only an
explicit cancel (Stop / stop_operation) ends one early. Because that can
take a while, these run through app/operations.py's start/status/stop
contract exactly like every other tool -- a slow one returns an
operation_id the model polls via check_operation_status, and
report_progress feeds that poll a human-readable "still waiting" line;
app/operations.py's own REGISTRY is what ChatSession.stop() reaches via
cancel_for_tab() to actually cancel one. These operations are ALSO
journaled locally (see companion_api.run_operation) so they survive a
backend restart -- that part is transparent to these tool handlers.

companion_list_sms_threads/companion_read_sms_thread are DIFFERENT (per
explicit instruction, 2026-09-25): a phone is not reliably reachable the
way an IMAP server is, so these never talk to the phone live at all --
they read Caroline's own local copy (companion_sms_store.py), kept fresh
by a separate background sync loop (companion_api.start_sms_sync_loop,
every 3 minutes, best-effort -- silently skips a cycle if the phone
doesn't answer in time). Instant, and correct as of the last successful
sync regardless of whether the phone happens to be reachable right this
moment.

companion_search_contacts_local (2026-10-07) is the contacts equivalent of
companion_search_sms_local below -- an automatic background sync
(companion_api.start_contacts_sync_loop, same ~3-minute cadence as SMS)
keeps a local copy (companion_contacts_store.py) of every paired phone's
address book, and this tool searches THAT, instantly, no phone round
trip. ALWAYS try this before companion_search_contacts (the live version)
or companion_list_contacts for anything name/number-lookup shaped --
those remain for the rare case the sync hasn't caught up yet, or a
feature (like companion_create_contact's write) that genuinely has to
touch the phone itself.

companion_search_sms_local (2026-10-07) searches the SAME local copy by
message content/address (companion_sms_store.search_messages) -- instant,
no phone round trip. This is the "try the local copy first" this module's
header already called for, but which had no actual search capability
until now (only thread listing/reading did). ALWAYS try this before
companion_search_sms below.

companion_search_sms (2026-09-30) is the deliberate FOURTH option: a live,
two-phase (same shape as the contacts tools) query straight to the
phone's real SMS table, for exactly the case the local copy can't answer
-- a conversation the periodic sync hasn't reached yet (sync runs every
~3 minutes), or one outside companion_sms_store's own retained window.
Slower (a real phone round trip, not instant) and not meant to replace
companion_search_sms_local as the default -- try the local copy first,
fall back to this when it comes up empty and the user's phrasing makes
clear the message should exist.

SW-login-gated (needs the user's own SquirrelWisdom account -- the same
one paired to the Android app). Uses sw_gate.py's shared
require_sw_or_prompt, the plain-error-if-logged-out convention every other
SW-gated plugin in backend-py already uses (the native auto-popup login
window isn't ported here yet -- see consult_plugin.py / ratatosk_plugin.py
for the same note).

Tab message-exchange (writing bounded recent history to
`tabs/<tabId>/history` after each turn, and polling `tabs/<tabId>/inbox`
to inject a phone-originated message into a live tab) is engine-level
wiring that belongs in chat_session.py / main.py, next to the scheduler
due-check loop -- NOT a plugin tool -- so it lives there, not here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.context_cap import cap_batch, cap_count, skipped_note, truncate
from app.logging_setup import log_event
from app.plugins.companion_api import (
    AmbiguousDeviceError,
    NoPairedDeviceError,
    PhoneUnreachableError,
    UnknownDeviceError,
    device_or_all_request,
    device_numbers,
    find_recent_duplicate_send,
    list_devices,
    remove_device,
    request_response,
    resolve_device,
    send_sms,
    sim_by_sub_id,
)
from app.plugins.companion_contacts_store import last_synced_at as contacts_last_synced_at
from app.plugins.companion_contacts_store import load_store as load_contacts_store
from app.plugins.companion_contacts_store import search_contacts as search_contacts_local
from app.plugins.companion_sms_store import last_sim_for_address, last_synced_at, list_all_threads, list_messages, list_threads, load_store, search_messages
from app.plugins.loader import Plugin, PluginTool
from app.plugins.voice_api import fuzzy_match
from app.policies import follow_explicit_parameters_instruction
from app.session_context import get_send, get_tab_id
from app.sw_gate import require_sw_or_prompt
from app.workspace_dir import WORKSPACE_DIR


def _device_error_text(exc: Exception) -> str:
    """Turns one of companion_api's device-resolution errors into a clear,
    model-facing message -- always names the paired numbers it knows
    about so the model can either ask the user which phone, or retry with
    a fromNumber it can infer from context."""
    if isinstance(exc, NoPairedDeviceError):
        return "No phone is currently paired to this account. The user needs to enable the companion feature on a phone first."
    numbers = [" / ".join(device_numbers(d)) or "(number not set)" for d in getattr(exc, "devices", [])]
    if isinstance(exc, AmbiguousDeviceError):
        return (
            f"More than one phone is paired ({', '.join(numbers)}) -- pass fromNumber to say which one, or call "
            "companion_list_phones first if you're not sure."
        )
    if isinstance(exc, UnknownDeviceError):
        return f"'{exc.phone_number}' doesn't match any paired phone. Paired numbers: {', '.join(numbers) or '(none)'}."
    return str(exc)


async def _gate() -> str | None:
    """Returns an error message if the SW login gate fails, else None."""
    gate = await require_sw_or_prompt(get_send())
    return None if gate.ok else gate.message


def _current_tab_id() -> str:
    tab_id = get_tab_id()
    if tab_id is None:
        raise RuntimeError("companion tool called outside a live ChatSession turn -- no tab_id in context.")
    return tab_id


async def companion_list_phones(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    devices = await list_devices()
    return {"text": _json([_phone_status(d) for d in devices])}


def _phone_status(device: dict[str, Any]) -> dict[str, Any]:
    status = {"phoneNumber": device.get("phoneNumber"), "model": device.get("model"), "online": device.get("online")}
    if len(device.get("sims") or []) > 1:
        # Two SIMs in one phone (2026-12-17): each number is a fromNumber of its own.
        status["sims"] = [{"number": s.get("number") or "(number not set on the phone)", "slot": (s.get("slot") or 0) + 1,
                           "carrier": s.get("carrier"), "defaultForTexts": bool(s.get("defaultSms"))} for s in device["sims"]]
    seen = device.get("lastSeenAt")
    if isinstance(seen, (int, float)):
        status["lastSeenAt"] = datetime.fromtimestamp(seen / 1000).astimezone().strftime("%Y-%m-%d %H:%M")
    if not device.get("online"):
        status["note"] = ("No check-in for a few minutes. This does not block anything: a text or a lookup is "
                          "queued and goes out when the phone answers, so call the tool.")
    return status


async def companion_remove_phone(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    """Unpairs a phone (e.g. a leftover test/emulator device, or one the
    user no longer uses) -- stops it showing up in companion_list_phones/
    being auto-picked by other companion_* tools. Only ever use this when
    the user has clearly identified a specific phone to remove; never guess
    which one, and never remove the only paired phone without the user
    naming it explicitly, even if it looks like a test device."""
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    from_number = str(args.get("fromNumber") or "").strip()
    if not from_number:
        return {"text": "fromNumber is required -- name exactly which paired phone to remove (see companion_list_phones).", "is_error": True}
    try:
        device = await resolve_device(from_number)
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return {"text": _device_error_text(exc), "is_error": True}
    await remove_device(device["deviceId"])
    return {"text": f"Removed {device.get('phoneNumber') or device['deviceId']} ({device.get('model') or 'unknown model'}) from the paired phones."}


async def companion_sms_send(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    to = str(args["to"]).strip()
    text = str(args["text"])
    if not to or not text:
        return {"text": "Both 'to' (a phone number) and 'text' are required.", "is_error": True}
    from_number = args.get("fromNumber")
    try:
        device = await _sending_device(str(from_number).strip() if from_number else None, to)
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return {"text": _device_error_text(exc), "is_error": True}
    sim = device.get("sim")
    duplicate = find_recent_duplicate_send(WORKSPACE_DIR, to, text)
    if duplicate is not None:
        log_event("plugin:companion", "sms_send_duplicate_blocked", to=to, earlier_op_id=duplicate.get("opId"), earlier_status=duplicate.get("status"))
        sent_at = datetime.fromtimestamp(duplicate["ts"]).strftime("%H:%M:%S")
        return {"text": f"An identical SMS to {to} was already sent at {sent_at} -- not sending it again. Tell the user it's already gone out."}
    try:
        result = await send_sms(WORKSPACE_DIR, _current_tab_id(), device["deviceId"], to, text, report_progress,
                                sim.get("subId") if sim else None)
    except PhoneUnreachableError as exc:
        return {"text": str(exc), "is_error": True}
    if result.get("ok"):
        number = (sim or {}).get("number") or device.get("phoneNumber")
        sent_from = f" from {number}" if number else ""
        return {"text": f"SMS sent to {to}{sent_from}."}
    return {"text": f"The phone couldn't send the SMS: {result.get('error', 'unknown error')}", "is_error": True}


async def _sending_device(from_number: str | None, to: str) -> dict[str, Any]:
    """The phone, and its SIM ("sim"), a text goes out from (2026-12-17, two SIMs in one phone). fromNumber named: the
    phone and SIM of that number. Not named: the SIM the conversation with `to` goes on (its latest message in the
    local copy), else the only paired phone with Android's default SIM for texts."""
    if from_number:
        return await resolve_device(from_number)
    found = last_sim_for_address(load_store(WORKSPACE_DIR), to)
    if found is not None:
        device_id, sub_id = found
        for device in await list_devices():
            sim = sim_by_sub_id(device, sub_id) if device["deviceId"] == device_id else None
            if sim is not None:
                return {**device, "sim": sim}
    return await resolve_device(None)


async def companion_list_sms_threads(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    # Reads the LOCAL copy (companion_sms_store.py) -- never talks to a
    # phone live, see this module's own header comment for why. Mirrors
    # email_list_messages' own unseenOnly: set up a schedule_reminder
    # ("every 15 minutes check my SMS") the same way you would for email,
    # calling this with unreadOnly=true each time and [[NO_UPDATE]] when
    # there's genuinely nothing new -- the periodic BACKGROUND sync that
    # keeps the local copy fresh is a separate, independent mechanism
    # (companion_api.start_sms_sync_loop), not triggered by this call.
    unread_only = bool(args.get("unreadOnly"))
    from_number = args.get("fromNumber")
    store = load_store(WORKSPACE_DIR)
    if from_number:
        try:
            device = await resolve_device(str(from_number).strip())
        except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
            return {"text": _device_error_text(exc), "is_error": True}
        sim = device.get("sim")
        threads = list_threads(store, device["deviceId"], unread_only=unread_only, sub_id=sim.get("subId") if sim else None)
        synced = last_synced_at(store, device["deviceId"])
    else:
        # No phone named -- across every paired phone, each thread already
        # tagged with its own phoneNumber (see list_all_threads).
        threads = list_all_threads(store, unread_only=unread_only)
        synced = last_synced_at(store)
    return {"text": _json({"lastSyncedAt": synced, "threads": threads})}


async def companion_read_sms_thread(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    thread_id = str(args["thread_id"]).strip()
    if not thread_id:
        return {"text": "'thread_id' is required (get one from companion_list_sms_threads).", "is_error": True}
    # Also reads the local copy -- see companion_list_sms_threads above.
    # thread_id is the composite, device-scoped key companion_list_sms_
    # threads already returned -- it alone is enough to find the right
    # phone's bucket, no separate fromNumber needed here.
    store = load_store(WORKSPACE_DIR)
    messages = list_messages(store, thread_id)
    if messages is None:
        return {"text": f"No SMS thread found for '{thread_id}' -- get a thread_id from companion_list_sms_threads first.", "is_error": True}
    # Bug fix (2026-10-16), confirmed live (full-plugin context-overflow audit, same
    # incident as email_batch_plugin.py's own fix): returned EVERY message in a thread,
    # no count limit, no truncation -- the same "many full bodies, one call" shape.
    for m in messages:
        if isinstance(m.get("body"), str):
            m["body"], _note = truncate(m["body"])
    included, skipped = cap_batch(messages, lambda m: str(m.get("body") or ""), lambda m: str(m.get("date")))
    result_text = _json({"lastSyncedAt": last_synced_at(store), "messages": included})
    if skipped:
        result_text += "\n\n" + skipped_note(skipped, 200_000, "This thread has more messages than fit in one call; ask for a narrower range if you need them.")
    return {"text": result_text}


async def companion_search_sms_local(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    query = args.get("query")
    address = args.get("address")
    if not query and not address:
        return {"text": "Give at least one of 'query' (text to search for) or 'address' (a number to filter to).", "is_error": True}
    limit = min(int(args.get("limit") or 50), 200)
    # Local copy (companion_sms_store.py) -- instant, no phone round trip.
    # See this module's own header comment for why this is tried BEFORE
    # companion_search_sms, not the other way round.
    store = load_store(WORKSPACE_DIR)
    results = search_messages(store, query=str(query) if query else None, address=str(address) if address else None, limit=limit)
    for m in results:
        if isinstance(m.get("body"), str):
            m["body"], _note = truncate(m["body"])
    return {"text": _json({"lastSyncedAt": last_synced_at(store), "messages": results})}


async def companion_list_contacts(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    try:
        contacts = await _contacts_request(args.get("fromNumber"), {"op": "list"}, report_progress)
    except (PhoneUnreachableError, AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return {"text": _device_error_text(exc) if not isinstance(exc, PhoneUnreachableError) else str(exc), "is_error": True}
    # Bug fix (2026-10-16), confirmed live (full-plugin context-overflow audit): no limit
    # parameter exists at all here, and companion_api.py's own multi-device fan-out
    # concatenates every paired phone's contacts with no merge-size cap either -- capped
    # here instead, after the fan-out, so it applies regardless of device count.
    contacts, cut = cap_count(contacts)
    text = _json(contacts)
    if cut:
        text += f"\n\n[... {cut} more contact(s) not shown; use companion_search_contacts to narrow ...]"
    return {"text": text}


async def companion_search_contacts(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    query = str(args["query"]).strip()
    if not query:
        return {"text": "'query' is required.", "is_error": True}
    try:
        contacts = await _contacts_request(args.get("fromNumber"), {"op": "search", "query": query}, report_progress)
    except (PhoneUnreachableError, AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return {"text": _device_error_text(exc) if not isinstance(exc, PhoneUnreachableError) else str(exc), "is_error": True}
    contacts, _cut = cap_count(contacts)
    return {"text": _json(contacts)}


async def companion_search_contacts_local(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    query = str(args["query"]).strip()
    if not query:
        return {"text": "'query' is required.", "is_error": True}
    # Local copy (companion_contacts_store.py), kept fresh automatically by
    # companion_api.start_contacts_sync_loop -- instant, no phone round
    # trip. See this module's own header comment for why this is tried
    # BEFORE companion_search_contacts.
    store = load_contacts_store(WORKSPACE_DIR)
    from_number = args.get("fromNumber")
    device_id = None
    if from_number:
        try:
            device_id = (await resolve_device(str(from_number).strip()))["deviceId"]
        except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
            return {"text": _device_error_text(exc), "is_error": True}
    results = search_contacts_local(store, query, device_id=device_id)
    if not results:
        # Bug fix (2026-10-15), confirmed live: search_contacts_local is a plain
        # case-insensitive SUBSTRING match (companion_contacts_store.py's own
        # search_contacts()) -- "Mikhail Murashov" never found a real contact
        # named "Mikhail Murashev" (one letter off). Falls back to the
        # search.fuzzy_match microagent over the FULL local pool (an empty
        # query to search_contacts_local returns everything, scoped to the
        # same device_id) only once the cheap/free substring match already
        # found nothing -- the common case stays instant and free.
        pool = search_contacts_local(store, "", device_id=device_id)
        if pool:
            candidates = [
                {"label": str(i), "text": f"{c['name']} ({', '.join(c['numbers'])})" if c.get("numbers") else c["name"]}
                for i, c in enumerate(pool)
            ]
            matched_labels = await fuzzy_match(query, candidates)
            if matched_labels:
                results = [pool[int(label)] for label in matched_labels if label.isdigit() and int(label) < len(pool)]
    results, _cut = cap_count(results)
    return {"text": _json({"lastSyncedAt": contacts_last_synced_at(store), "contacts": results})}


async def companion_create_contact(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    name = str(args.get("name") or "").strip()
    numbers_arg = args.get("numbers")
    numbers = [str(n).strip() for n in numbers_arg if str(n).strip()] if isinstance(numbers_arg, list) else []
    if not name or not numbers:
        return {"text": "'name' and at least one entry in 'numbers' are required.", "is_error": True}
    # Unlike list/search (which default to every paired phone), a save has
    # to land on exactly ONE phone's address book -- auto-picked only when
    # there's just one paired, same as companion_sms_send.
    from_number = args.get("fromNumber")
    try:
        device = await resolve_device(str(from_number).strip() if from_number else None)
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return {"text": _device_error_text(exc), "is_error": True}
    try:
        result = await request_response(
            WORKSPACE_DIR, _current_tab_id(), device["deviceId"], "contacts",
            {"op": "create", "name": name, "numbers": numbers}, report_progress,
        )
    except PhoneUnreachableError as exc:
        return {"text": str(exc), "is_error": True}
    if isinstance(result, dict) and result.get("ok"):
        return {"text": f"Saved contact '{name}' ({', '.join(numbers)}) on {device.get('phoneNumber') or 'the phone'}."}
    error = result.get("error") if isinstance(result, dict) else str(result)
    return {"text": f"Could not save the contact: {error or 'unknown error'}", "is_error": True}


async def companion_get_logs(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    """Added 2026-10-04, per explicit instruction, after a real incident:
    an SMS send looked like it failed with a vague "internal error" and
    there was no way to see what the phone itself actually saw/did (which
    device it picked, what SmsManager returned, ...) without asking the
    user to manually open the app and share its log file. Pulls the
    companion app's own on-device log tail through the same two-phase
    request-family protocol as contacts/sms_query -- a genuinely new
    "logs" family, not a new mechanism (see CompanionOpsService.kt's
    handleLogsOp for the phone side)."""
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    from_number = args.get("fromNumber")
    try:
        device = await resolve_device(str(from_number).strip() if from_number else None)
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return {"text": _device_error_text(exc), "is_error": True}
    max_chars = args.get("maxChars")
    payload = {"op": "tail", "maxChars": int(max_chars)} if max_chars else {"op": "tail"}
    try:
        result = await request_response(WORKSPACE_DIR, _current_tab_id(), device["deviceId"], "logs", payload, report_progress)
    except PhoneUnreachableError as exc:
        return {"text": str(exc), "is_error": True}
    if not isinstance(result, dict) or not result.get("ok"):
        error = result.get("error") if isinstance(result, dict) else str(result)
        return {"text": f"Could not get logs from the phone: {error or 'unknown error'}", "is_error": True}
    note = " (truncated to the most recent portion -- ask for a larger maxChars if you need more)" if result.get("truncated") else ""
    return {"text": f"Log tail from {device.get('phoneNumber') or 'the phone'}{note}:\n\n{result.get('log') or '(empty)'}"}


async def _device_request(family: str, from_number: Any, payload: dict[str, Any], report_progress: Any) -> Any:
    """Thin wrapper over companion_api.device_or_all_request (shared with
    main.py's REST endpoints, see that function's own docstring for the
    fan-out behavior) -- just supplies this plugin's own WORKSPACE_DIR/
    tab_id."""
    return await device_or_all_request(WORKSPACE_DIR, _current_tab_id(), family, from_number, payload, report_progress)


async def _contacts_request(from_number: Any, payload: dict[str, Any], report_progress: Any) -> Any:
    return await _device_request("contacts", from_number, payload, report_progress)


async def companion_search_sms(args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    gate_msg = await _gate()
    if gate_msg:
        return {"text": gate_msg, "is_error": True}
    query = args.get("query")
    address = args.get("address")
    if not query and not address:
        return {"text": "Give at least one of 'query' (text to search for) or 'address' (a number to filter to).", "is_error": True}
    raw_limit = args.get("limit")
    limit = min(int(raw_limit), 200) if raw_limit else 50
    payload = {"op": "search", "query": query, "address": address, "limit": limit}
    try:
        result = await _device_request("sms_query", args.get("fromNumber"), payload, report_progress)
    except (PhoneUnreachableError, AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return {"text": _device_error_text(exc) if not isinstance(exc, PhoneUnreachableError) else str(exc), "is_error": True}
    # Bug fix (2026-10-16): `limit` was forwarded to the phone but never enforced here,
    # and multi-device fan-out (companion_api.py) can multiply it again -- capped
    # defensively on whatever shape comes back, same as companion_search_sms_local.
    messages = result.get("messages") if isinstance(result, dict) else result if isinstance(result, list) else None
    if isinstance(messages, list):
        for m in messages:
            if isinstance(m, dict) and isinstance(m.get("body"), str):
                m["body"], _note = truncate(m["body"])
        capped, _cut = cap_count(messages)
        if isinstance(result, dict):
            result["messages"] = capped
        else:
            result = capped
    return {"text": _json(result)}


def _json(value: Any) -> str:
    import json
    return json.dumps(value, ensure_ascii=False, indent=2)


def _usage_instructions() -> str:
    return (
        "The companion_* tools reach the user's OWN paired Android phone(s) (their real SIM/number), through the "
        "Caroline companion app -- ONE app: the chat with you and the texts are the same program, so never tell the "
        "user they need another one. A phone shown as offline does not block sending: the text is queued until the "
        "phone answers. Say you cannot send only after the tool itself has refused. More than one phone can be paired at once -- call companion_list_phones to see "
        "what's currently paired and each one's number. Every tool that acts on one specific phone takes an "
        "optional fromNumber: omit it and it auto-picks the only paired phone, or fails with a clear error "
        "listing the paired numbers if there's more than one (so ask the user which phone, or infer it from "
        "context, then retry with fromNumber set). companion_list_sms_threads / companion_list_contacts / "
        "companion_search_contacts default to querying EVERY paired phone when fromNumber is omitted (each "
        "result tagged with which phone it came from) -- that's a deliberate default, not just a fallback, "
        "since \"across all my phones\" is a normal thing to ask. companion_sms_send is the one exception: it "
        "REQUIRES an unambiguous single phone (auto-picked only when exactly one is paired) since a real message "
        "can only go out from one SIM at a time.\n\n"
        "One phone can hold two SIMs, each with its own number (companion_list_phones shows them under sims). Every "
        "such number is a fromNumber of its own: companion_sms_send(fromNumber=<that SIM's number>) sends from that "
        "SIM. Without fromNumber a text goes from the SIM the conversation with that person is on, else from the "
        "SIM the phone uses for texts by default. Never say a number of the user's is not paired before looking at "
        "the sims of every phone.\n\n"
        "Each two-phase call (send, contacts) is transactional: the phone first has to ACCEPT the request (no "
        "timeout on this -- it may take a while if the phone is asleep or briefly offline; you'll just keep "
        "polling) and only then does a bounded window start for it to actually FINISH (about 10 minutes after "
        "acceptance). A 'phone unreachable'-style error only means that finishing window elapsed AFTER "
        "acceptance -- it does not mean the app isn't paired at all. Cancel via stop_operation if the user no "
        "longer wants to wait; nothing else gives up on its own.\n\n"
        "companion_sms_send sends a REAL text message from the user's real phone number to a real recipient -- "
        "this is a higher-consequence action than most tools you have. Do not send one on your own initiative "
        "or on a vague instruction; only send when the user has clearly asked you to send a specific message to "
        "a specific person/number, and quote back the exact recipient (and which phone, if more than one is "
        "paired) and text you're about to send if there's any ambiguity.\n\n"
        "companion_list_contacts / companion_search_contacts are read-only phone lookups (two-phase, may take a "
        "while -- same timing note as above). Contacts and SMS content are personal data: use what you read to "
        "do what the user asked, don't volunteer or repeat more of it than the task needs.\n\n"
        "companion_list_sms_threads / companion_read_sms_thread are DIFFERENT from every other companion_* tool: "
        "they never talk to a phone live, they read Caroline's own local copy of the SMS, kept fresh "
        "automatically in the background every ~3 minutes for every paired phone -- always instant, no waiting, "
        "no 'phone unreachable' possible. Because the sync is automatic, YOU still have to actually call "
        "companion_list_sms_threads (unreadOnly=true) to notice anything new -- the sync itself never tells you "
        "or the user about new messages, it only keeps the data ready for when you check. If the user wants to "
        "be told about new texts periodically (\"let me know when I get a new SMS\", \"check my texts every 15 "
        "minutes\"), set that up with schedule_reminder the same way you would for \"check my email every "
        "morning\" -- on each firing, call companion_list_sms_threads(unreadOnly=true) and reply with exactly "
        "[[NO_UPDATE]] if there's genuinely nothing new. Each thread's own threadId already encodes which phone "
        "it's from -- pass it straight to companion_read_sms_thread, no fromNumber needed there.\n\n"
        + follow_explicit_parameters_instruction()
    )


PLUGIN = Plugin(
    name="companion",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "companion_list_phones",
            "List every Android phone currently paired to this account (phone number, model, and whether it's "
            "recently checked in; offline does not block sending, the text is queued). Call this when more than one phone might be paired and you need to know "
            "which numbers exist before picking a fromNumber for another companion_* tool.",
            {},
            companion_list_phones,
        ),
        PluginTool(
            "companion_remove_phone",
            "Unpair a phone from this account (e.g. a leftover test/emulator device). fromNumber is required -- "
            "always name exactly which paired phone, from companion_list_phones; never guess or assume.",
            {"fromNumber": str},
            companion_remove_phone,
        ),
        PluginTool(
            "companion_sms_send",
            "Send a real SMS from one of the user's own paired Android phones (their real number) to a "
            "recipient. Higher real-world consequence than most tools -- only use it when the user has clearly "
            "asked you to send a specific message to a specific number. If more than one phone is paired, pass "
            "fromNumber to say which one sends it (otherwise this fails with the list of paired numbers to "
            "choose from). Never gives up until the phone accepts AND then finishes (or the request is "
            "cancelled) -- see get_tool_instructions for the exact timing.",
            {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "The recipient's phone number."},
                    "text": {"type": "string", "description": "The message text."},
                    "fromNumber": {"type": "string", "description": "The number to send from: a paired phone's number, or the number of one SIM of a phone with two SIMs. Optional: without it the text goes from the SIM the conversation with this person is on, else from the only paired phone's default SIM."},
                },
                "required": ["to", "text"],
            },
            companion_sms_send,
        ),
        PluginTool(
            "companion_list_sms_threads",
            "List SMS conversation threads (recent threads, each with a thread id, the other party, a snippet, "
            "an unread count, and which phone it's on), plus lastSyncedAt. Reads Caroline's own local copy -- "
            "instant, no waiting, works even if a phone is offline right now (may just be slightly stale). "
            "Omit fromNumber to list across EVERY paired phone at once (the normal case); pass it to look at "
            "just one. Pass unreadOnly=true to check for new messages only, and see get_tool_instructions for "
            "how to check periodically via schedule_reminder.",
            # Full JSON schema, not the {name: type} shorthand: that shorthand
            # makes every key required regardless of `| None`, which would
            # force these on every call.
            {
                "type": "object",
                "properties": {
                    "unreadOnly": {"type": "boolean", "description": "Only return threads with unread messages. Defaults to false (all recent threads)."},
                    "fromNumber": {"type": "string", "description": "Only list threads from this paired phone. Defaults to every paired phone."},
                },
                "required": [],
            },
            companion_list_sms_threads,
        ),
        PluginTool(
            "companion_read_sms_thread",
            "Read the messages in one SMS thread, by its thread id (from companion_list_sms_threads -- that id "
            "already identifies which phone it's on, so nothing else is needed here). Reads Caroline's own "
            "local copy -- instant, no waiting.",
            {"thread_id": str},
            companion_read_sms_thread,
        ),
        PluginTool(
            "companion_list_contacts",
            "List contacts (name + numbers). Omit fromNumber to gather contacts from EVERY paired phone at once "
            "(each tagged with sourceNumber); pass it to look at just one phone's contacts. May take a while -- "
            "see get_tool_instructions.",
            {
                "type": "object",
                "properties": {"fromNumber": {"type": "string", "description": "Only look at this paired phone's contacts. Defaults to every paired phone."}},
                "required": [],
            },
            companion_list_contacts,
        ),
        PluginTool(
            "companion_search_contacts_local",
            "Search contacts by name or number substring, in Caroline's own local copy (companion_contacts_"
            "store, refreshed automatically every ~3 minutes) -- instant, no phone round trip, no waiting. "
            "ALWAYS try this BEFORE companion_search_contacts/companion_list_contacts (the live, slow, "
            "phone-round-trip versions below).",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Name or number substring to search for."},
                    "fromNumber": {"type": "string", "description": "Only search this paired phone's synced contacts. Defaults to every paired phone."},
                },
                "required": ["query"],
            },
            companion_search_contacts_local,
        ),
        PluginTool(
            "companion_search_contacts",
            "Search contacts by name or number substring, directly ON THE PHONE, live -- SLOWER than "
            "companion_search_contacts_local, only use this AFTER that one comes up empty (the sync hasn't "
            "caught up yet). Omit fromNumber to search EVERY paired phone's contacts at once (each match tagged "
            "with sourceNumber); pass it to search just one phone. May take a while -- see get_tool_instructions.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Name or number substring to search for."},
                    "fromNumber": {"type": "string", "description": "Only search this paired phone's contacts. Defaults to every paired phone."},
                },
                "required": ["query"],
            },
            companion_search_contacts,
        ),
        PluginTool(
            "companion_create_contact",
            "Save a new contact (name + one or more phone numbers) to one of the user's paired phones -- e.g. "
            "when a number comes up in an SMS thread or conversation and the user wants it saved. Modifies the "
            "user's real address book; only use it when they've clearly asked you to save a specific name/number "
            "(or confirmed one you proposed). If more than one phone is paired, pass fromNumber to say which "
            "one's address book to save it to (otherwise this fails with the list of paired numbers to choose "
            "from) -- unlike the list/search tools, a save always lands on exactly one phone.",
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The contact's display name."},
                    "numbers": {"type": "array", "items": {"type": "string"}, "description": "One or more phone numbers for this contact."},
                    "fromNumber": {"type": "string", "description": "Which paired phone's address book to save to, if more than one is paired. Optional when only one phone is paired."},
                },
                "required": ["name", "numbers"],
            },
            companion_create_contact,
        ),
        PluginTool(
            "companion_search_sms_local",
            "Search SMS/MMS by content and/or sender, in Caroline's own local copy (companion_sms_store, "
            "refreshed every ~3 minutes) -- instant, no phone round trip, no waiting. ALWAYS try this BEFORE "
            "companion_search_sms (the live, slow, phone-round-trip version below) -- only fall back to that "
            "one if this comes up empty and the user's phrasing makes clear the message should exist. Pass "
            "query (text to find in the message body), address (a phone number to filter to), or both.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Text to search for in the message body."},
                    "address": {"type": "string", "description": "A phone number to filter results to."},
                    "limit": {"type": "integer", "description": "Max messages to return, across all paired phones. Defaults to 50."},
                },
                "required": [],
            },
            companion_search_sms_local,
        ),
        PluginTool(
            "companion_search_sms",
            "Search for SMS directly ON THE PHONE, live, right now -- SLOWER than companion_search_sms_local "
            "(a real phone round trip, not instant) -- only use this AFTER that one comes up empty, since it "
            "finds a message even if the local copy hasn't synced it yet or never reached "
            "it (e.g. an old conversation outside the local copy's own bootstrap window). Pass query (text to "
            "find in the message body), address (a phone number to filter to), or both; omit both only for "
            "'just the most recent messages, period'. Omit fromNumber to search EVERY paired phone at once "
            "(each hit tagged with sourceNumber); pass it to search just one. May take a while -- see "
            "get_tool_instructions.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Text to search for in the message body."},
                    "address": {"type": "string", "description": "A phone number to filter results to."},
                    "limit": {"type": "integer", "description": "Max messages to return (per phone). Defaults to 50, capped at 200."},
                    "fromNumber": {"type": "string", "description": "Only search this paired phone. Defaults to every paired phone."},
                },
                "required": [],
            },
            companion_search_sms,
        ),
        PluginTool(
            "companion_get_logs",
            "Get the tail of the companion app's OWN on-device log from a paired phone -- for debugging a "
            "companion problem itself (an SMS send that failed or behaved oddly, device pairing confusion, a "
            "request that never got answered), not for anything the user asked about normally. Shows what the "
            "phone actually did/saw: which device id handled a request, what the underlying send call returned, "
            "errors, etc. If more than one phone is paired, pass fromNumber to say which one (otherwise this "
            "fails with the list of paired numbers to choose from).",
            {
                "type": "object",
                "properties": {
                    "fromNumber": {"type": "string", "description": "Which paired phone to get logs from, if more than one is paired. Optional when only one phone is paired."},
                    "maxChars": {"type": "integer", "description": "Max characters of log to return, from the end (most recent). Defaults to 20000, capped at 1000000."},
                },
                "required": [],
            },
            companion_get_logs,
        ),
    ],
)
