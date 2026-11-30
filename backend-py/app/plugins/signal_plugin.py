"""signal -- LLM-facing tools over app/signal_channel.py's Signal
connections. Fifth and last of the planned messenger integrations
(docs/MESSENGER_INTEGRATIONS_PLAN.md, 2026-10-06).

TWO accounts, same split as Telegram's (2026-10-11): "self" (default) is
Caroline's own Signal account (linked as her own secondary device) -- she
may read and reply there as herself, no extra permission needed.
"owner" is the human owner's own personal Signal account -- read freely,
but only send AS the owner when they have explicitly asked for that
specific message. Signal has no bot/app API at all -- signal-cli is the
standard way any third-party integration talks to it, for either account.

Attachments, contacts, groups (2026-10-11), matching the Telegram/
WhatsApp plugins' surface where Signal's own protocol actually has an
equivalent -- it doesn't always: Signal has no "add contact" call
distinct from messaging someone (any phone number can be messaged
directly, no prior contact needed, same as WhatsApp), so
signal_update_contact (set a local name) is the closest analog, not a
separate add/delete. Signal groups are also fully decentralized -- there
is no call that deletes a group "for everyone", not even for its creator
(every member keeps an independent copy) -- signal_delete_group
approximates one the same way whatsapp_delete_group does, and says so.

Usernames (2026-10-16): a Signal username (e.g. "alice.01", Signal's own
feature for being reachable with no phone number shared at all) needs no
prior contact either -- every `to`/`target`/`recipient` param here accepts
one directly, alongside a phone number or a group id (see
app/signal_channel.py's own _recipient_value/_USERNAME for the exact shape
signal-cli expects).
"""

from __future__ import annotations

from typing import Any

from app.signal_channel import (
    ACCOUNTS,
    DEFAULT_ACCOUNT,
    SignalError,
    create_group,
    delete_group,
    download_attachment,
    get_person,
    is_valid_account,
    list_contacts,
    list_groups,
    quit_group,
    send_file,
    send_message,
    set_block,
    start_login,
    update_contact_name,
    update_group_members,
)
from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR
from app.context_cap import cap_count
from app.plugins.loader import Plugin, PluginTool
from app.plugins.messenger_search import find_by_name


def _account_or_error(args: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    account = str(args.get("account") or DEFAULT_ACCOUNT).strip()
    if not is_valid_account(account):
        return account, {"text": f'"account" must be one of {", ".join(ACCOUNTS)}, not {account!r}.', "is_error": True}
    return account, None


async def signal_login(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    try:
        message = await start_login(WORKSPACE_DIR, account)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": message}


async def signal_list_contacts(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    try:
        contacts = await list_contacts(account)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    contacts, _cut = cap_count(contacts)
    return {"text": str(contacts)}


async def signal_send_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    to = str(args["to"]).strip()
    text = str(args["text"])
    try:
        await send_message(account, to, text)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Sent to {to}."}


async def signal_send_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    to = str(args.get("to") or "").strip()
    path = str(args.get("path") or "").strip()
    if not to or not path:
        return {"text": 'signal_send_file needs "to" and "path".', "is_error": True}
    try:
        await send_file(account, to, path, args.get("caption"))
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Sent {path} to {to}."}


async def signal_download_attachment(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    ref = str(args.get("ref") or "").strip()
    if not ref:
        return {"text": 'signal_download_attachment needs "ref" from a proactive Signal notification.', "is_error": True}
    save_path = str(args.get("savePath") or "").strip() or None
    try:
        path = await download_attachment(account, ref, save_path)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Saved to {path}."}


async def signal_update_contact(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    recipient = str(args.get("recipient") or "").strip()
    if not recipient:
        return {"text": 'signal_update_contact needs "recipient".', "is_error": True}
    try:
        await update_contact_name(account, recipient, args.get("name"), args.get("givenName"), args.get("familyName"))
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Updated contact {recipient}."}


async def signal_block_user(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    target = str(args.get("target") or "").strip()
    if not target:
        return {"text": 'signal_block_user needs "target".', "is_error": True}
    try:
        await set_block(account, target, True)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Blocked {target}."}


async def signal_unblock_user(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    target = str(args.get("target") or "").strip()
    if not target:
        return {"text": 'signal_unblock_user needs "target".', "is_error": True}
    try:
        await set_block(account, target, False)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Unblocked {target}."}


async def signal_get_info(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """Everything signal-cli knows about one person (2026-10-23)."""
    account, error = _account_or_error(args)
    if error:
        return error
    who = str(args.get("who") or "").strip()
    if not who:
        return {"text": 'signal_get_info needs "who".', "is_error": True}
    try:
        info = await get_person(account, who)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    log_event("plugin:signal", "get_info", account=account, found=bool(info.get("contact") or info.get("status")))
    return {"text": str(info)}


async def signal_list_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """One group's details and members, from the detailed group list."""
    account, error = _account_or_error(args)
    if error:
        return error
    group_id = str(args.get("groupId") or "").strip()
    if not group_id:
        return {"text": 'signal_list_members needs "groupId".', "is_error": True}
    try:
        groups = await list_groups(account)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    group = next((g for g in groups if g.get("id") == group_id), None)
    if group is None:
        return {"text": f"No Signal group {group_id} on this account -- signal_list_groups/signal_find_group give the ids.", "is_error": True}
    log_event("plugin:signal", "list_members", account=account, members=len(group.get("members") or []))
    return {"text": str(group)}


async def signal_list_groups(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    try:
        groups = await list_groups(account)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    groups, _cut = cap_count(groups)
    return {"text": str(groups)}


async def signal_find_group(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    query = str(args["query"]).strip()
    if not query:
        return {"text": 'signal_find_group needs "query".', "is_error": True}
    try:
        groups = await list_groups(account)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    matches = await find_by_name(query, groups)
    matches, _cut = cap_count(matches)
    return {"text": str(matches)}


async def signal_create_group(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    name = str(args.get("name") or "").strip()
    members = [str(m) for m in (args.get("members") or [])]
    if not name:
        return {"text": 'signal_create_group needs "name".', "is_error": True}
    if not members:
        return {"text": 'signal_create_group needs at least one "members" entry.', "is_error": True}
    try:
        group_id = await create_group(account, name, members)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f'Created group "{name}" (id {group_id}).'}


async def _group_members_tool(args: dict[str, Any], field: str, verb: str) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    group_id = str(args.get("groupId") or "").strip()
    members = [str(m) for m in (args.get("members") or [])]
    if not group_id or not members:
        return {"text": 'needs "groupId" and at least one "members" entry.', "is_error": True}
    try:
        await update_group_members(account, group_id, **{field: members})
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"{verb} {len(members)} member(s) in {group_id}."}


async def signal_add_group_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_members_tool(args, "add", "Added")


async def signal_remove_group_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_members_tool(args, "remove", "Removed")


async def signal_promote_group_admins(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_members_tool(args, "promote", "Promoted")


async def signal_demote_group_admins(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_members_tool(args, "demote", "Demoted")


async def signal_leave_group(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    group_id = str(args.get("groupId") or "").strip()
    if not group_id:
        return {"text": 'signal_leave_group needs "groupId".', "is_error": True}
    try:
        await quit_group(account, group_id, delete=bool(args.get("delete")), new_admins=[str(a) for a in (args.get("newAdmins") or [])] or None)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Left {group_id}."}


async def signal_delete_group(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    group_id = str(args.get("groupId") or "").strip()
    if not group_id:
        return {"text": 'signal_delete_group needs "groupId".', "is_error": True}
    try:
        await delete_group(account, group_id)
    except SignalError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"{group_id} emptied and left -- Signal has no true group delete (every member keeps an independent copy), so every other member this account could remove was removed first, then this account quit too."}


def _usage_instructions() -> str:
    return (
        "Two accounts, same split as Telegram's: `account=\"self\"` (default) is Caroline's own Signal "
        "account, linked as her own secondary device -- read/reply there freely, no extra permission needed. "
        "`account=\"owner\"` is the human owner's own personal Signal account -- read freely, but only send AS "
        "the owner when they have explicitly asked you to send that specific message. Signal has no bot/app "
        "API at all -- signal-cli (the standard tool for this) is how either account is reached. `to`/"
        "`target`/`recipient` accept the exact phone number (E.164, e.g. +15551234567), a Signal USERNAME "
        "(e.g. \"alice.01\", with or without a leading \"u:\" -- Signal's own feature for being reached with "
        "no phone number shared at all), or a group id -- distinguished automatically (a group id never "
        "starts with \"+\" and never has username's required \".NNN\" suffix). signal_login(account=...) is "
        "one-time setup per account (a QR code image opens automatically to scan in the Signal app's Linked "
        "Devices screen) -- call it only when the user has explicitly asked to connect that account, never on "
        "your own initiative. There's no model-facing message search here -- only contacts, groups, and "
        "sending.\n"
        "Like WhatsApp, Signal needs no prior contact to message a number OR a username cold -- either can be "
        "messaged directly, no add-contact step. signal_update_contact just sets a local display name (the "
        "closest Signal equivalent to telegram_add_contact); signal_block_user/signal_unblock_user work on "
        "either a recipient or a group.\n"
        "Attachments: a proactive notification for an incoming photo/video/document/voice message says so "
        "(\"Attached: ...\") and gives a \"ref\" -- download it with signal_download_attachment(ref) before "
        "using it (omit savePath for a default location). signal_send_file(to, path, caption) sends a local "
        "file.\n"
        "Groups: signal_create_group(name, members) needs at least one other member. "
        "signal_add_group_members/signal_remove_group_members/signal_promote_group_admins/"
        "signal_demote_group_admins all take (groupId, members). signal_delete_group is an approximation, "
        "not a true delete -- Signal has none at all, see its own description; signal_leave_group just "
        "leaves (optionally passing newAdmins if this account is the only admin)."
    )


PLUGIN = Plugin(
    name="signal",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "signal_login",
            "Connects Caroline to a Signal account as a linked device: opens a QR code image to scan in the "
            "Signal app for that account (Settings > Linked Devices > Link New Device). `account`: \"self\" "
            "to connect Caroline's own Signal account, \"owner\" to connect the human owner's personal "
            "account -- always confirm which one before calling this.",
            {"account": str | None}, signal_login,
        ),
        PluginTool(
            "signal_list_contacts",
            "Lists an account's Signal contacts known to signal-cli. `account`: \"self\" (default) or \"owner\".",
            {"account": str | None}, signal_list_contacts,
        ),
        PluginTool(
            "signal_send_message",
            "Sends a Signal message. `to` is a phone number (E.164), a Signal username (e.g. \"alice.01\"), or "
            "a group id -- no add-contact step needed first, for a number or a username either. `account`: "
            "\"self\" (default) or \"owner\" -- only send as \"owner\" when the user "
            "has explicitly asked for this specific message.",
            {"to": str, "text": str, "account": str | None}, signal_send_message,
        ),
        PluginTool(
            "signal_send_file",
            "Sends a local file as a Signal attachment. `to` is a phone number, a Signal username, or a group "
            "id. Optional "
            "`caption` (sent as the message text alongside the attachment). `account`: \"self\" (default) or "
            "\"owner\" -- same owner-impersonation rule as signal_send_message.",
            {"to": str, "path": str, "caption": str | None, "account": str | None}, signal_send_file,
        ),
        PluginTool(
            "signal_download_attachment",
            "Downloads a Signal message's attached media to a local file. `ref` comes from a proactive "
            "Signal notification (\"Attached: ...\"). `savePath` is optional -- omit it to save under a "
            "default Caroline folder and get the resulting path back. `account`: \"self\" (default) or "
            "\"owner\".",
            {"ref": str, "savePath": str | None, "account": str | None}, signal_download_attachment,
        ),
        PluginTool(
            "signal_update_contact",
            "Sets a local display name for a Signal contact (creating a local contact entry if one didn't "
            "exist). `recipient` is their phone number or Signal username. At least one of `name`, "
            "`givenName`, `familyName`. "
            "`account`: \"self\" (default) or \"owner\".",
            {"recipient": str, "name": str | None, "givenName": str | None, "familyName": str | None, "account": str | None}, signal_update_contact,
        ),
        PluginTool(
            "signal_block_user",
            "Blocks a Signal contact or group. `target` is a phone number, Signal username, or group id. "
            "`account`: \"self\" "
            "(default) or \"owner\" -- blocking on the owner's own account is a real decision about who can "
            "reach them; only do it when they have asked for it.",
            {"target": str, "account": str | None}, signal_block_user,
        ),
        PluginTool(
            "signal_unblock_user",
            "Reverses signal_block_user. `target` is a phone number, Signal username, or group id. `account`: \"self\" "
            "(default) or \"owner\".",
            {"target": str, "account": str | None}, signal_unblock_user,
        ),
        PluginTool(
            "signal_list_groups",
            "Lists an account's Signal groups with their ids and members. `account`: \"self\" (default) or "
            "\"owner\".",
            {"account": str | None}, signal_list_groups,
        ),
        PluginTool(
            "signal_get_info",
            "Everything Signal tells this account about one person: phone number (when they share it), uuid, "
            "username, the name saved in contacts and their own profile name, the profile's \"about\" text, "
            "whether they are blocked, and whether the number/username is registered on Signal. `who` is a phone "
            "number, a uuid (from a notification) or a username. Reads only. `account`: \"self\" (default) or "
            "\"owner\".",
            {"who": str, "account": str | None}, signal_get_info,
        ),
        PluginTool(
            "signal_list_members",
            "One Signal group's details and members (numbers/uuids, admins, pending members). `groupId` is the "
            "group's id from signal_list_groups/signal_find_group or a notification. `account`: \"self\" "
            "(default) or \"owner\".",
            {"groupId": str, "account": str | None}, signal_list_members,
        ),
        PluginTool(
            "signal_find_group",
            "Finds the group(s) matching a name/description, by MEANING (transliteration, diminutives, typos, "
            "word order) -- never exact text. Use this instead of signal_list_groups whenever you're looking "
            "for one specific group rather than browsing. Returns the same row shape as signal_list_groups, "
            "only the ones that actually match -- possibly empty if genuinely nothing fits. `account`: "
            "\"self\" (default) or \"owner\".",
            {"query": str, "account": str | None}, signal_find_group,
        ),
        PluginTool(
            "signal_create_group",
            "Creates a Signal group. `members` needs at least one other phone number -- a group cannot be "
            "created with just yourself. `account`: \"self\" (default) or \"owner\".",
            {"name": str, "members": list, "account": str | None}, signal_create_group,
        ),
        PluginTool(
            "signal_add_group_members",
            "Adds members to a Signal group. `groupId` is the group's id; `members` is a list of phone "
            "numbers. `account`: \"self\" (default) or \"owner\".",
            {"groupId": str, "members": list, "account": str | None}, signal_add_group_members,
        ),
        PluginTool(
            "signal_remove_group_members",
            "Removes members from a Signal group. `groupId` is the group's id; `members` is a list of phone "
            "numbers. `account`: \"self\" (default) or \"owner\".",
            {"groupId": str, "members": list, "account": str | None}, signal_remove_group_members,
        ),
        PluginTool(
            "signal_promote_group_admins",
            "Promotes members to admin in a Signal group. `groupId` is the group's id; `members` is a list "
            "of phone numbers. `account`: \"self\" (default) or \"owner\".",
            {"groupId": str, "members": list, "account": str | None}, signal_promote_group_admins,
        ),
        PluginTool(
            "signal_demote_group_admins",
            "Demotes admins back to regular members in a Signal group. `groupId` is the group's id; "
            "`members` is a list of phone numbers. `account`: \"self\" (default) or \"owner\".",
            {"groupId": str, "members": list, "account": str | None}, signal_demote_group_admins,
        ),
        PluginTool(
            "signal_leave_group",
            "Leaves a Signal group (does not delete it). `groupId` is the group's id. Optional `delete` also "
            "drops this account's local copy of the group. Optional `newAdmins` (phone numbers) is required "
            "if this account is currently the group's only admin. `account`: \"self\" (default) or \"owner\".",
            {"groupId": str, "delete": bool | None, "newAdmins": list | None, "account": str | None}, signal_leave_group,
        ),
        PluginTool(
            "signal_delete_group",
            "Approximates deleting a Signal group: removes every other member this account can, then leaves "
            "for good. Signal has no true group-delete call at all (every member keeps an independent copy, "
            "even the creator can't force a delete elsewhere) -- this is the closest available. `groupId` is "
            "the group's id. `account`: \"self\" (default) or \"owner\".",
            {"groupId": str, "account": str | None}, signal_delete_group,
        ),
    ],
)


# Discovery tools (2026-11-30): search, join, leave, read -- see app/plugins/messenger_discovery.py.
from app import signal_history as _history
from app.signal_channel import _rpc_call as _signal_rpc, is_connected as _signal_connected
from app.plugins import messenger_discovery as _md


async def _sg_find_my_chats(account: str, query: str, limit: int) -> Any:
    people = [{"kind": "contact", **c} for c in await list_contacts(account)]
    groups = [{"kind": "group", **g} for g in await list_groups(account)]
    return cap_count(await find_by_name(query, [r for r in people + groups if r.get("name") or r.get("id")]))[0]


async def _sg_search_messages(account: str, query: str, limit: int) -> Any:
    return _history.search(account, query, limit)


async def _sg_join(account: str, target: str) -> str:
    if "signal.group" not in target:
        raise SignalError("target must be a Signal group link (https://signal.group/#...): a group is joined only by its link.")
    await _signal_rpc(account, "joinGroup", {"uri": target.strip()})
    return "Asked Signal to join the group (it may need an admin's approval)."


async def _sg_leave(account: str, target: str) -> str:
    group_id = target.strip()
    named = [g for g in await list_groups(account) if str(g.get("name") or "").lower() == group_id.lower()]
    if len(named) == 1:
        group_id = named[0]["id"]
    await quit_group(account, group_id)
    return f"Left {group_id}."


async def _sg_read_post(account: str, target: str, with_comments: bool, limit: int) -> Any:
    rows = _history.read(account, target, max(1, min(limit, 200)))
    if not rows:
        raise SignalError("nothing stored for that chat: Signal keeps no history, only messages received while Caroline was connected are stored.")
    return rows


_CAPS = _md.Capabilities(
    label="Signal",
    accounts=lambda: [a for a in ACCOUNTS if _signal_connected(a)],
    find_my_chats=_sg_find_my_chats,
    search_messages=_sg_search_messages,
    join=_sg_join,
    leave=_sg_leave,
    read_post=_sg_read_post,
    errors=(SignalError,),
    refusals={
        "public": "Signal has no directory of people, channels or groups; a person is reached by phone number or username, a group by its link",
        "comments": "Signal has no posts or comments; the address of a chat (group id, number or name) gives the messages stored from it",
    },
    valid_account=is_valid_account,
    default_account=DEFAULT_ACCOUNT,
)
PLUGIN.tools.extend(_md.make_tools("signal", _CAPS))
