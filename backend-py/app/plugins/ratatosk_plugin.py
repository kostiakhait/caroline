"""ratatosk -- ports backend/src/ratatoskTools.ts. MCP tools for Ratatosk
(SquirrelWisdom's messenger). Every tool takes `account: "self" | "owner"`
(renamed from the original `as: "owner"|"caroline"`, 2026-10-13, per explicit
instruction: same convention every other two-account messenger plugin uses
-- telegram_plugin.py's `account: str = DEFAULT_ACCOUNT`, etc. -- so the SAME
tool set drives both identities: "owner" acts as the user's own SquirrelWisdom
session (their messages, their contacts -- broad standing authorization, no
per-message confirmation needed, per the user's own explicit sign-off),
"self" acts as Caroline's own separate Ratatosk account
(ratatosk_own_account.py), if one has been registered.

The "owner" identity's SW-login gate goes through sw_gate.py's shared
require_sw_or_prompt -- same auto-popping native login window every other
SW-gated tool uses (opens once per logout, stays quiet on repeat refusals
until the user explicitly logs in or logs out again).

ratatosk_channel.py's background poll loop now watches BOTH accounts
automatically (2026-10-13, per explicit instruction -- it used to watch only
"self"; the owner's own Ratatosk correspondence had no automatic watcher at
all, unlike every other messenger's "owner" account). It reuses
resolve_ratatosk_session below rather than duplicating the gate+credentials+
mint_v2_session logic.
"""

from __future__ import annotations

import json
from typing import Any

from app.context_cap import cap_batch, cap_count, skipped_note, truncate
from app.plugins.loader import Plugin, PluginTool
from app.plugins.messenger_search import find_by_name
from app.plugins.notes_api import load_credentials
from app.plugins.ratatosk_api import (
    conference_link,
    create_conference,
    find_or_create_dm,
    get_recent_messages,
    list_conversations,
    send_message,
)
from app.plugins.ratatosk_own_account import (
    ensure_own_ratatosk_account,
    get_own_v2_session,
    has_own_ratatosk_account,
    own_ratatosk_email,
)
from app.plugins.sw_api import mint_v2_session
from app.session_context import get_send
from app.sw_gate import require_sw_or_prompt
from app.workspace_dir import WORKSPACE_DIR


DEFAULT_ACCOUNT = "self"


async def resolve_ratatosk_session(account: str, background: bool = False) -> tuple[str, str]:
    """Per explicit instruction (2026-10-13): renamed from _resolve_session
    (parameter `as_`) and exported (no longer private) so ratatosk_channel.py
    can reuse the exact same gate+credentials+mint_v2_session logic for the
    owner account's own automatic polling, instead of duplicating it.

    `background`: the channel's poll loop, outside any ChatSession turn. There get_send() raised, so every
    owner tick from 2026-10-13 to 2026-11-22 ended "skipped (No active session send() context ...)" -- the
    owner's account was never polled once. With no window to open from there, it is signed in or not, and the
    session is the shared cached one (login_api.get_cached_v2_session), not a fresh login every 15 s."""
    if account == "owner" and background:
        from app.login_api import get_cached_v2_session

        creds = load_credentials()
        if creds is None:
            raise RuntimeError("the owner is not signed in to SquirrelWisdom")
        session = await get_cached_v2_session()
        if not session:
            raise RuntimeError("no SquirrelWisdom session for the owner right now")
        return session, creds["email"]
    if account == "owner":
        gate = await require_sw_or_prompt(get_send())
        if not gate.ok:
            raise RuntimeError(gate.message)
        creds = load_credentials()
        assert creds is not None  # gate.ok guarantees this
        session = await mint_v2_session(creds["email"], creds["password"])
        return session, creds["email"]
    if not has_own_ratatosk_account(WORKSPACE_DIR):
        raise RuntimeError("Caroline has no Ratatosk account yet -- use ensure_ratatosk_own_account first.")
    session = await get_own_v2_session(WORKSPACE_DIR)
    email = own_ratatosk_email(WORKSPACE_DIR)
    assert email is not None
    return session, email


async def ratatosk_identity_status(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    owner_creds = load_credentials()
    caroline_email = own_ratatosk_email(WORKSPACE_DIR) if has_own_ratatosk_account(WORKSPACE_DIR) else None
    payload = {
        "owner": {"loggedIn": True, "email": owner_creds["email"]} if owner_creds else {"loggedIn": False},
        "self": {"registered": True, "email": caroline_email} if caroline_email else {"registered": False},
    }
    return {"text": json.dumps(payload, ensure_ascii=False)}


async def ensure_ratatosk_own_account(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    result = await ensure_own_ratatosk_account(WORKSPACE_DIR)
    if not result["ok"]:
        return {"text": f"Failed: {result['error']}", "is_error": True}
    return {"text": f"Caroline's Ratatosk account: {result['email']}"}


async def ratatosk_list_conversations(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    session, sender_email = await resolve_ratatosk_session(args.get("account") or DEFAULT_ACCOUNT)
    conversations = await list_conversations(session, sender_email)
    conversations, cut = cap_count(conversations)
    text = json.dumps(conversations, ensure_ascii=False)
    if cut:
        text += f"\n\n[... {cut} more conversation(s) not shown; narrow with ratatosk_find_conversation ...]"
    return {"text": text}


async def ratatosk_find_conversation(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"text": 'ratatosk_find_conversation needs "query".', "is_error": True}
    session, sender_email = await resolve_ratatosk_session(args.get("account") or DEFAULT_ACCOUNT)
    conversations = await list_conversations(session, sender_email)
    matches = await find_by_name(query, conversations)
    matches, _cut = cap_count(matches)
    return {"text": json.dumps(matches, ensure_ascii=False)}


async def ratatosk_get_messages(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    # Bug fix (2026-10-16), confirmed live: this used to return every message of
    # `days` days concatenated with NO cap at all -- not even a message-count limit,
    # the single most exposed tool found in the full-plugin context-overflow audit
    # (see email_batch_plugin.py's own 2026-10-16 fix for the original incident).
    session, _sender_email = await resolve_ratatosk_session(args.get("account") or DEFAULT_ACCOUNT)
    messages = await get_recent_messages(session, args["groupId"], args.get("days") or 2)
    for m in messages:
        if isinstance(m.get("text"), str):
            m["text"], _note = truncate(m["text"])
    included, skipped = cap_batch(messages, lambda m: str(m.get("text") or ""), lambda m: str(m.get("id") or m.get("ts")))
    lines = [json.dumps(included, ensure_ascii=False)]
    if skipped:
        lines.append(skipped_note(skipped, 200_000, "Call again with a smaller `days` to see the rest in full."))
    return {"text": "\n\n".join(lines)}


async def ratatosk_send_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    session, sender_email = await resolve_ratatosk_session(args.get("account") or DEFAULT_ACCOUNT)
    await send_message(session, args["groupId"], sender_email, args["text"])
    return {"text": "Sent."}


async def ratatosk_start_chat_with(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    session, sender_email = await resolve_ratatosk_session(args.get("account") or DEFAULT_ACCOUNT)
    group_id = await find_or_create_dm(session, sender_email, args["email"])
    return {"text": group_id}


async def ratatosk_create_conference(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    group_id = str(args.get("groupId") or "").strip()
    session, sender_email = await resolve_ratatosk_session(args.get("account") or DEFAULT_ACCOUNT)
    if group_id:
        conversations = await list_conversations(session, sender_email)
        if not any(c.get("groupId") == group_id for c in conversations):
            return {"text": f"{sender_email} is not in a Ratatosk conversation {group_id}; its conference cannot be opened "
                            "from this account.", "is_error": True}
        room = f"g:{group_id}"
        how = "the conference of this conversation: its members join by the link, its admins host"
    else:
        room = await create_conference(session)
        how = f"a new meeting hosted by {sender_email}: anyone with a SquirrelWisdom account joins by the link"
    return {"text": json.dumps({"room": room, "link": conference_link(room), "what": how}, ensure_ascii=False)}


_ACCOUNT_DESC = (
    '"owner" acts as the user\'s own account (their messages, their contacts). "self" (the default) acts as '
    "your own separate Ratatosk account, if you have one (see ensure_ratatosk_own_account)."
)


PLUGIN = Plugin(
    name="ratatosk",
    tools=[
        PluginTool(
            "ratatosk_identity_status",
            "Reports both Ratatosk identities: whether the user is logged into their own SquirrelWisdom "
            "account and what its email is, and whether you (Caroline) have your own separate Ratatosk "
            "account and what ITS email is. Call this before acting on Ratatosk if you're not sure which "
            "identity applies, or to avoid confusing who sent/received a given message.",
            {}, ratatosk_identity_status,
        ),
        PluginTool(
            "ensure_ratatosk_own_account",
            "Registers Caroline's own, separate Ratatosk account if one doesn't already exist (a real "
            "mailbox on navlink.net plus a SquirrelWisdom account, both generated automatically -- no user "
            'input needed). Idempotent: if you already have one, just reports it. Needed before using any '
            'ratatosk_* tool with account:"self" (the default).',
            {}, ensure_ratatosk_own_account,
        ),
        PluginTool(
            "ratatosk_list_conversations",
            "Lists Ratatosk conversations (each a group, including 2-person DMs) for the given identity. "
            + _ACCOUNT_DESC,
            {"account": str | None}, ratatosk_list_conversations,
        ),
        PluginTool(
            "ratatosk_find_conversation",
            "Finds the conversation(s) matching a name/description, by MEANING (transliteration, diminutives, "
            "typos, word order) -- never exact text. Use this instead of ratatosk_list_conversations whenever "
            "you're looking for one specific person/group rather than browsing. Returns the same row shape as "
            "ratatosk_list_conversations, only the ones that actually match -- possibly empty if genuinely "
            "nothing fits. " + _ACCOUNT_DESC,
            {"query": str, "account": str | None}, ratatosk_find_conversation,
        ),
        PluginTool(
            "ratatosk_get_messages",
            "Gets recent messages in a Ratatosk conversation (by groupId, from ratatosk_list_conversations) "
            "for the given identity, oldest first. " + _ACCOUNT_DESC,
            {"account": str | None, "groupId": str, "days": int | None}, ratatosk_get_messages,
        ),
        PluginTool(
            "ratatosk_send_message",
            "Sends a message in a Ratatosk conversation as the given identity. For account:\"owner\" this "
            "genuinely sends as the user, indistinguishable from them typing it themselves -- you have standing "
            "authorization for this specific channel (confirmed with the user), so no separate per-message "
            "confirmation is needed, but the message content still has to be something you actually know to "
            "be true (never invent facts in a message sent to a real person). " + _ACCOUNT_DESC,
            {"account": str | None, "groupId": str, "text": str}, ratatosk_send_message,
        ),
        PluginTool(
            "ratatosk_start_chat_with",
            "Finds or creates a direct-message conversation with the given email address, as the given "
            "identity, and returns its groupId (use that with ratatosk_get_messages/ratatosk_send_message). "
            + _ACCOUNT_DESC,
            {"account": str | None, "email": str}, ratatosk_start_chat_with,
        ),
        PluginTool(
            "ratatosk_create_conference",
            "Creates a Ratatosk video conference (call/meeting) and returns its link to send to the participants. "
            "Without groupId: a new meeting hosted by the given identity, joined by anyone with a SquirrelWisdom "
            "account who has the link. With groupId (from ratatosk_find_conversation): the conference of that "
            "conversation, joined by its members. Creating it sends nothing to anyone; send the link yourself "
            "(ratatosk_send_message, email) when that is what was asked. " + _ACCOUNT_DESC,
            {"account": str | None, "groupId": str | None}, ratatosk_create_conference,
        ),
    ],
)


# Discovery tools (2026-11-30): search, read -- see app/plugins/messenger_discovery.py. Ratatosk's API has no join,
# leave or public directory; those tools say so.
from app.plugins import messenger_discovery as _md

SEARCH_DAYS = 30
SEARCH_CONVERSATIONS = 40


async def _rt_find_my_chats(account: str, query: str, limit: int) -> Any:
    session, sender_email = await resolve_ratatosk_session(account)
    return cap_count(await find_by_name(query, await list_conversations(session, sender_email)))[0]


async def _rt_search_messages(account: str, query: str, limit: int) -> Any:
    """The text in the last SEARCH_DAYS days of the most recent conversations (Ratatosk's API has no text search)."""
    session, sender_email = await resolve_ratatosk_session(account)
    needle = query.strip().lower()
    hits: list[dict[str, Any]] = []
    for conversation in (await list_conversations(session, sender_email))[:SEARCH_CONVERSATIONS]:
        group_id = conversation.get("groupId") or conversation.get("id")
        if not group_id:
            continue
        for m in await get_recent_messages(session, group_id, SEARCH_DAYS):
            if needle in str(m.get("text") or "").lower():
                hits.append({"groupId": group_id, "conversation": conversation.get("name"), "from": m.get("sender") or m.get("from"),
                             "ts": m.get("ts"), "text": truncate(str(m.get("text")))[0]})
    return hits[-limit:]


async def _rt_read_post(account: str, target: str, with_comments: bool, limit: int) -> Any:
    session, _email = await resolve_ratatosk_session(account)
    return (await get_recent_messages(session, target.strip(), SEARCH_DAYS))[-max(1, min(limit, 200)):]


_CAPS = _md.Capabilities(
    label="Ratatosk",
    accounts=lambda: [a for a in ("self", "owner") if (a == "owner" and load_credentials()) or (a == "self" and has_own_ratatosk_account(WORKSPACE_DIR))],
    find_my_chats=_rt_find_my_chats,
    search_messages=_rt_search_messages,
    read_post=_rt_read_post,
    errors=(RuntimeError,),
    refusals={
        "public": "Ratatosk has no directory of people or groups; a person is reached by their email (ratatosk_start_chat_with)",
        "join": "Ratatosk offers no way to join a conversation; a member must add the account",
        "leave": "Ratatosk offers no way to leave a conversation",
        "comments": "Ratatosk has no posts or comments; the address of a conversation (groupId) gives its latest messages",
    },
    valid_account=lambda account: account in ("self", "owner"),
    default_account=DEFAULT_ACCOUNT,
)
PLUGIN.tools.extend(_md.make_tools("ratatosk", _CAPS))
