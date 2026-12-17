"""whatsapp -- LLM-facing tools over app/whatsapp_channel.py's WhatsApp
connections, run through Caroline's own browser (web.whatsapp.com): the person signs in once in a
visible window of hers (a QR scan), then the same profile runs quietly in the background.

TWO accounts, same split as Telegram's (2026-10-11): "self" (default) is
Caroline's own WhatsApp account -- she may read and reply there as
herself, no extra permission needed; "owner" is the human owner's own
personal WhatsApp account -- read freely, but only send AS the owner when
they have explicitly asked for that specific message. Acts via an
WhatsApp Web in Caroline's own browser either way -- there is
no official API for a personal account. See whatsapp_channel.py's own doc
comment for the real, stated risk (WhatsApp could restrict/ban an account
at their discretion) and for why "self" needs an actual second phone
number to link, same prerequisite class as Telegram's own app registration.

Contacts, attachments, groups (2026-10-11), matching the Telegram plugin's
surface where WhatsApp's own protocol actually has an equivalent --  it
doesn't always: WhatsApp has no server-side contact list to add/delete
(contacts live in the phone, not on WhatsApp's servers), so there's no
whatsapp_add_contact; whatsapp_check_number/whatsapp_block_user/
whatsapp_unblock_user are the real analogs instead. WhatsApp also has no
true group deletion -- whatsapp_delete_group approximates it (see its own
description) rather than claiming something WhatsApp can't actually do.
"""

from __future__ import annotations

from typing import Any

from app.whatsapp_channel import (
    ACCOUNTS,
    DEFAULT_ACCOUNT,
    WhatsAppError,
    check_number,
    create_group,
    delete_group,
    download_media,
    get_info,
    is_valid_account,
    leave_group,
    list_chats,
    send_file,
    send_message,
    set_block,
    start_login,
    update_group_participants,
)
from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR
from app.context_cap import cap_batch, cap_count, skipped_note
from app.plugins.loader import Plugin, PluginTool
from app.plugins.messenger_search import find_by_name


def _to_jid(raw: str) -> str:
    """Unlike Telegram, WhatsApp needs no prior contact/dialog to message a
    number cold -- but the channel still needs the full jid, not a bare phone
    number, to send to. A plain number (no "@") is turned into the
    standard individual jid form; anything already containing "@" (an
    individual jid, or a group's "...@g.us") is passed through unchanged."""
    raw = raw.strip()
    if "@" in raw:
        return raw
    digits = "".join(c for c in raw if c.isdigit())
    return f"{digits}@s.whatsapp.net"


def _account_or_error(args: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    account = str(args.get("account") or DEFAULT_ACCOUNT).strip()
    if not is_valid_account(account):
        return account, {"text": f'"account" must be one of {", ".join(ACCOUNTS)}, not {account!r}.', "is_error": True}
    return account, None


async def whatsapp_login(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    try:
        message = await start_login(WORKSPACE_DIR, account)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": message}


async def whatsapp_list_chats(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    try:
        chats = await list_chats(account)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    chats, _cut = cap_count(chats)
    return {"text": str(chats)}


async def whatsapp_find_chat(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    query = str(args["query"]).strip()
    if not query:
        return {"text": 'whatsapp_find_chat needs "query".', "is_error": True}
    try:
        chats = await list_chats(account)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    matches = await find_by_name(query, chats)
    matches, _cut = cap_count(matches)
    return {"text": str(matches)}


async def whatsapp_send_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    to = _to_jid(str(args["to"]))
    text = str(args["text"])
    try:
        await send_message(account, to, text)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Sent to {to}."}


async def whatsapp_check_number(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    phone = "".join(c for c in str(args.get("phone") or "") if c.isdigit())
    if not phone:
        return {"text": 'whatsapp_check_number needs "phone".', "is_error": True}
    try:
        exists, jid = await check_number(account, phone)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    if not exists:
        return {"text": f"{phone} is not on WhatsApp (or has hidden itself from this check)."}
    return {"text": f"{phone} is on WhatsApp, jid {jid}."}


async def whatsapp_get_info(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """A person's number, names, "about" text and business profile, or a
    group's subject, description, owner and members (2026-10-23)."""
    account, error = _account_or_error(args)
    if error:
        return error
    raw = str(args.get("who") or "").strip()
    if not raw:
        return {"text": 'whatsapp_get_info needs "who".', "is_error": True}
    jid = _to_jid(raw)
    try:
        info = await get_info(account, jid)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    log_event("plugin:whatsapp", "get_info", account=account, kind=info.get("kind"))
    members = info.pop("participants", None)
    lines = [str({key: value for key, value in info.items() if value not in (None, "")})]
    if members is not None:
        included, skipped = cap_batch(members, lambda r: str(r), lambda r: str(r.get("id")))
        lines.append(f"members: {included}")
        if skipped:
            lines.append(skipped_note(skipped, 200_000, "Look up the ones you need with whatsapp_get_info."))
    return {"text": "\n\n".join(lines)}


async def whatsapp_list_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """A group's members only: whatsapp_get_info of the group."""
    raw = str(args.get("group") or "").strip()
    if not raw.endswith("@g.us"):
        return {"text": 'whatsapp_list_members needs "group": a group jid ending in "@g.us" (from whatsapp_list_chats or a notification).', "is_error": True}
    return await whatsapp_get_info({"who": raw, "account": args.get("account")}, _rp)


async def whatsapp_block_user(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    raw = str(args.get("jid") or "").strip()
    if not raw:
        return {"text": 'whatsapp_block_user needs "jid".', "is_error": True}
    jid = _to_jid(raw)
    try:
        await set_block(account, jid, True)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Blocked {jid}."}


async def whatsapp_unblock_user(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    raw = str(args.get("jid") or "").strip()
    if not raw:
        return {"text": 'whatsapp_unblock_user needs "jid".', "is_error": True}
    jid = _to_jid(raw)
    try:
        await set_block(account, jid, False)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Unblocked {jid}."}


async def whatsapp_download_attachment(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    ref = str(args.get("ref") or "").strip()
    if not ref:
        return {"text": 'whatsapp_download_attachment needs "ref" from a proactive WhatsApp notification.', "is_error": True}
    save_path = str(args.get("savePath") or "").strip() or None
    try:
        path = await download_media(account, ref, save_path)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Saved to {path}."}


async def whatsapp_send_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    raw = str(args.get("to") or "").strip()
    path = str(args.get("path") or "").strip()
    if not raw or not path:
        return {"text": 'whatsapp_send_file needs "to" and "path".', "is_error": True}
    to = _to_jid(raw)
    try:
        await send_file(account, to, path, args.get("caption"))
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Sent {path} to {to}."}


async def whatsapp_create_group(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    subject = str(args.get("subject") or "").strip()
    participants = [_to_jid(str(p)) for p in (args.get("participants") or [])]
    if not subject:
        return {"text": 'whatsapp_create_group needs "subject".', "is_error": True}
    if not participants:
        return {"text": 'whatsapp_create_group needs at least one "participants" jid or phone number.', "is_error": True}
    try:
        jid = await create_group(account, subject, participants)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f'Created group "{subject}" (jid {jid}).'}


async def _group_participants_tool(args: dict[str, Any], action: str, verb: str) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    jid = str(args.get("jid") or "").strip()
    participants = [_to_jid(str(p)) for p in (args.get("participants") or [])]
    if not jid or not participants:
        return {"text": 'needs "jid" and at least one "participants" entry.', "is_error": True}
    try:
        await update_group_participants(account, jid, participants, action)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"{verb} {len(participants)} participant(s) in {jid}."}


async def whatsapp_add_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_participants_tool(args, "add", "Added")


async def whatsapp_remove_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_participants_tool(args, "remove", "Removed")


async def whatsapp_promote_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_participants_tool(args, "promote", "Promoted")


async def whatsapp_demote_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return await _group_participants_tool(args, "demote", "Demoted")


async def whatsapp_leave_group(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    jid = str(args.get("jid") or "").strip()
    if not jid:
        return {"text": 'whatsapp_leave_group needs "jid".', "is_error": True}
    try:
        await leave_group(account, jid)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"Left {jid}."}


async def whatsapp_delete_group(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    jid = str(args.get("jid") or "").strip()
    if not jid:
        return {"text": 'whatsapp_delete_group needs "jid".', "is_error": True}
    try:
        await delete_group(account, jid)
    except WhatsAppError as exc:
        return {"text": str(exc), "is_error": True}
    return {"text": f"{jid} emptied and left -- WhatsApp has no true group delete, so every other participant this account could remove was removed first, then this account left too."}


def _usage_instructions() -> str:
    return (
        "Two accounts, same split as Telegram's: `account=\"self\"` (default) is Caroline's own WhatsApp "
        "account -- read/reply there freely, no extra permission needed. `account=\"owner\"` is the human "
        "owner's own personal WhatsApp (their real chats) -- read freely, but only send AS the owner when "
        "they have explicitly asked you to send that specific message; both run in WhatsApp Web inside Caroline's "
        "own browser. `to`/`jid`/"
        "`participants` everywhere accept either the exact WhatsApp jid (from whatsapp_list_chats, a "
        "proactive notification, or a group's own jid) or a plain phone number -- converted to a jid "
        "automatically, never a guessed name. whatsapp_login(account=...) is one-time setup per account (a WhatsApp "
        "window opens with a QR code; the user scans it with the phone, and after that the window goes to the "
        "background by itself) -- call it only when the user has explicitly asked to connect that account, "
        "or when a note says the account has signed out, never on your own initiative. whatsapp_find_chat(query) finds a chat by name/description, judged by meaning -- "
        "use it instead of whatsapp_list_chats when looking for one specific chat; both list the chats "
        "WhatsApp Web shows. A chat whose jid is not known yet is listed with an id like \"Name@chat.name\" -- use "
        "that id as `to` as it is.\n"
        "Unlike Telegram, WhatsApp needs no prior contact/dialog to message a number cold -- any registered "
        "number can be messaged directly, no add-contact step. whatsapp_check_number is purely an optional "
        "preflight (is this number even on WhatsApp); whatsapp_block_user/whatsapp_unblock_user are the real "
        "contact-management analogs here, since WhatsApp has no server-side contact list to add/delete.\n"
        "Attachments: a proactive notification for an incoming photo/video/document/voice message says so "
        "(\"media\": ...) and gives a \"ref\" -- download it with whatsapp_download_attachment(ref) before "
        "using it (omit savePath for a default location); unlike Telegram, that ref only works for a short "
        "while after the message arrives (WhatsApp gives no way to re-fetch an old message later). "
        "whatsapp_send_file(to, path, caption) sends a local file.\n"
        "Groups: whatsapp_create_group(subject, participants) needs at least one other member. "
        "whatsapp_add_members/whatsapp_remove_members/whatsapp_promote_members/whatsapp_demote_members all "
        "take (jid, participants). whatsapp_delete_group is an approximation, not a true delete -- see its own "
        "description; whatsapp_leave_group just leaves."
    )


PLUGIN = Plugin(
    name="whatsapp",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "whatsapp_login",
            "Connects Caroline to a WhatsApp account: opens a WhatsApp window with a QR code to scan with "
            "WhatsApp on the phone for that account (Linked Devices > Link a Device); once the chats show, the "
            "window goes to the background and the account is handled quietly -- a sign-in needed only once. "
            "`account`: \"self\" to connect Caroline's own WhatsApp account, \"owner\" to connect the human "
            "owner's personal account -- always confirm which one before calling this.",
            {"account": str | None}, whatsapp_login,
        ),
        PluginTool(
            "whatsapp_list_chats",
            "Lists an account's WhatsApp chats as WhatsApp Web shows them (name, unread count, last message), each with its id -- the id "
            "to use for whatsapp_send_message. `account`: \"self\" (default) or \"owner\".",
            {"account": str | None}, whatsapp_list_chats,
        ),
        PluginTool(
            "whatsapp_find_chat",
            "Finds the chat(s) matching a name/description, by MEANING (transliteration, diminutives, typos, "
            "word order) -- never exact text. Use this instead of whatsapp_list_chats whenever you're looking "
            "for one specific person/group rather than browsing. Returns the same row shape as "
            "whatsapp_list_chats, only the ones that actually match -- possibly empty if genuinely nothing "
            "fits. `account`: \"self\" (default) or \"owner\".",
            {"query": str, "account": str | None}, whatsapp_find_chat,
        ),
        PluginTool(
            "whatsapp_send_message",
            "Sends a WhatsApp message. `to` is the exact jid or a phone number (see this plugin's own "
            "usage_instructions) -- no add-contact step needed first, unlike Telegram. `account`: \"self\" "
            "(default) or \"owner\" -- only send as \"owner\" when the user has explicitly asked for this "
            "specific message.",
            {"to": str, "text": str, "account": str | None}, whatsapp_send_message,
        ),
        PluginTool(
            "whatsapp_check_number",
            "Checks whether a phone number is registered on WhatsApp at all. Purely optional -- "
            "whatsapp_send_message works on a number directly without this. `account`: \"self\" (default) or "
            "\"owner\".",
            {"phone": str, "account": str | None}, whatsapp_check_number,
        ),
        PluginTool(
            "whatsapp_get_info",
            "Everything WhatsApp tells this account about one person or group. A person: jid, phone number, "
            "the name saved in contacts and the name they set themselves, whether the number is on WhatsApp, "
            "their \"about\" text, business profile if any. A group: subject, description, owner, creation date "
            "and every member (jid, phone, name, admin). `who` is a jid (a person's, an \"@lid\" one, or a "
            "group's \"...@g.us\" -- from whatsapp_list_chats or a notification's sender/jid) or a phone number. "
            "A number hidden behind an \"@lid\" id is not revealed by WhatsApp. Reads only. `account`: \"self\" "
            "(default) or \"owner\".",
            {"who": str, "account": str | None}, whatsapp_get_info,
        ),
        PluginTool(
            "whatsapp_list_members",
            "Lists a WhatsApp group's members (jid, phone, name, admin) with the group's own details. `group` "
            "is the group's jid (\"...@g.us\"). `account`: \"self\" (default) or \"owner\".",
            {"group": str, "account": str | None}, whatsapp_list_members,
        ),
        PluginTool(
            "whatsapp_block_user",
            "Blocks someone on WhatsApp. `jid` is their exact jid or phone number. `account`: \"self\" "
            "(default) or \"owner\" -- blocking on the owner's own account is a real decision about who can "
            "reach them; only do it when they have asked for it.",
            {"jid": str, "account": str | None}, whatsapp_block_user,
        ),
        PluginTool(
            "whatsapp_unblock_user",
            "Reverses whatsapp_block_user. `jid` is their exact jid or phone number. `account`: \"self\" "
            "(default) or \"owner\".",
            {"jid": str, "account": str | None}, whatsapp_unblock_user,
        ),
        PluginTool(
            "whatsapp_download_attachment",
            "Downloads a WhatsApp message's attached media (photo/video/document/voice/...) to a local file. "
            "`ref` comes from a proactive WhatsApp notification (\"media\": ...) -- only usable for a short "
            "while after the message arrives, unlike Telegram's messageId. `savePath` is optional -- omit it "
            "to save under a default Caroline folder and get the resulting path back. `account`: \"self\" "
            "(default) or \"owner\".",
            {"ref": str, "savePath": str | None, "account": str | None}, whatsapp_download_attachment,
        ),
        PluginTool(
            "whatsapp_send_file",
            "Sends a local file as a WhatsApp attachment (photo/video/document/voice -- guessed from the "
            "file's own extension). `to` is a jid or phone number. Optional `caption`. `account`: \"self\" "
            "(default) or \"owner\" -- same owner-impersonation rule as whatsapp_send_message.",
            {"to": str, "path": str, "caption": str | None, "account": str | None}, whatsapp_send_file,
        ),
        PluginTool(
            "whatsapp_create_group",
            "Creates a WhatsApp group. `participants` needs at least one other jid/phone number -- a group "
            "cannot be created with just yourself. `account`: \"self\" (default) or \"owner\".",
            {"subject": str, "participants": list, "account": str | None}, whatsapp_create_group,
        ),
        PluginTool(
            "whatsapp_add_members",
            "Adds members to a WhatsApp group. `jid` is the group's jid; `participants` is a list of "
            "jids/phone numbers. `account`: \"self\" (default) or \"owner\".",
            {"jid": str, "participants": list, "account": str | None}, whatsapp_add_members,
        ),
        PluginTool(
            "whatsapp_remove_members",
            "Removes members from a WhatsApp group. `jid` is the group's jid; `participants` is a list of "
            "jids/phone numbers. `account`: \"self\" (default) or \"owner\".",
            {"jid": str, "participants": list, "account": str | None}, whatsapp_remove_members,
        ),
        PluginTool(
            "whatsapp_promote_members",
            "Promotes members to admin in a WhatsApp group. `jid` is the group's jid; `participants` is a "
            "list of jids/phone numbers. `account`: \"self\" (default) or \"owner\".",
            {"jid": str, "participants": list, "account": str | None}, whatsapp_promote_members,
        ),
        PluginTool(
            "whatsapp_demote_members",
            "Demotes admins back to regular members in a WhatsApp group. `jid` is the group's jid; "
            "`participants` is a list of jids/phone numbers. `account`: \"self\" (default) or \"owner\".",
            {"jid": str, "participants": list, "account": str | None}, whatsapp_demote_members,
        ),
        PluginTool(
            "whatsapp_leave_group",
            "Leaves a WhatsApp group (does not delete it). `jid` is the group's jid. `account`: \"self\" "
            "(default) or \"owner\".",
            {"jid": str, "account": str | None}, whatsapp_leave_group,
        ),
        PluginTool(
            "whatsapp_delete_group",
            "Approximates deleting a WhatsApp group: removes every other participant this account can, then "
            "leaves. WhatsApp has no true group-delete call, so this is the closest available -- the group "
            "ends up empty and inaccessible, including to this account. `jid` is the group's jid. `account`: "
            "\"self\" (default) or \"owner\".",
            {"jid": str, "account": str | None}, whatsapp_delete_group,
        ),
    ],
)


# Discovery tools (2026-11-30): search, join, leave, read a post -- see app/plugins/messenger_discovery.py.
from app import whatsapp_discovery as _discovery
from app.whatsapp_channel import is_connected
from app.plugins import messenger_discovery as _md


async def _wa_find_my_chats(account: str, query: str, limit: int) -> Any:
    matches = await find_by_name(query, await list_chats(account))
    return cap_count(matches)[0]


_CAPS = _md.Capabilities(
    label="WhatsApp",
    accounts=lambda: [a for a in ACCOUNTS if is_connected(a)],
    find_my_chats=_wa_find_my_chats,
    search_messages=_discovery.search_messages,
    search_public=_discovery.search_public,
    join=_discovery.join,
    leave=_discovery.leave,
    read_post=_discovery.read_post,
    errors=(WhatsAppError,),
    refusals={
        "public": "it has a directory of channels only; people and groups outside this account's chats cannot be searched "
                  "(the channel directory was searched)",
        "join": "a group is joined by its invite link (chat.whatsapp.com/...) and a channel by its link (whatsapp.com/channel/...), not by name",
        "comments": "WhatsApp channels have no comments, only the posts below",
    },
    valid_account=is_valid_account,
    default_account=DEFAULT_ACCOUNT,
)
PLUGIN.tools.extend(_md.make_tools("whatsapp", _CAPS))
