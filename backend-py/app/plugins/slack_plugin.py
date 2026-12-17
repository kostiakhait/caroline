"""slack -- LLM-facing tools over app/slack_channel.py's Slack connection.
First of the planned messenger integrations (docs/MESSENGER_INTEGRATIONS_PLAN.md,
2026-10-06). Read and send from turn one, not read-only -- per explicit
instruction.

TWO accounts, same split as Telegram's (2026-10-11): `account="self"`
(default) is Caroline's own separate Slack bot identity -- read/reply
there freely, no extra permission needed, but it only sees channels/DMs
the bot itself was invited to. `account="owner"` acts AS the human owner
(their own DMs and every channel they're a member of, same as opening
Slack themselves) -- read freely, but only send as them when they've
explicitly asked for that specific message. See slack_channel.py's own
doc comment for why both share one Socket Mode connection and why the
bot-token half isn't confirmed working against a live install yet.
"""

from __future__ import annotations

from typing import Any

from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from app.slack_channel import (
    ACCOUNTS,
    DEFAULT_ACCOUNT,
    SlackLoginError,
    get_token_for_account,
    run_oauth_login,
)
from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR
from app.context_cap import cap_batch, skipped_note, truncate
from app.plugins.loader import Plugin, PluginTool
from app.plugins.messenger_search import find_by_name


def _account_or_error(args: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    account = str(args.get("account") or DEFAULT_ACCOUNT).strip()
    if account not in ACCOUNTS:
        return account, {"text": f'"account" must be one of {", ".join(ACCOUNTS)}, not {account!r}.', "is_error": True}
    return account, None


def _client_or_error(account: str) -> tuple[AsyncWebClient | None, dict[str, Any] | None]:
    token = get_token_for_account(WORKSPACE_DIR, account)
    if not token:
        return None, {"text": f'Slack ("{account}") isn\'t linked yet -- use slack_login(account="{account}") first.', "is_error": True}
    return AsyncWebClient(token=token), None


async def slack_login(_args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    def _progress(message: str) -> None:
        if report_progress is not None:
            report_progress(message)

    try:
        result = await run_oauth_login(WORKSPACE_DIR, _progress)
    except SlackLoginError as exc:
        return {"text": str(exc), "is_error": True}
    team = result.get("team") or "your Slack workspace"
    bot_note = " Caroline's own bot identity was also linked." if result.get("hasBotToken") else " (No separate bot identity came back -- only the owner's own account is usable for now.)"
    return {"text": f"Signed in to Slack ({team}). Try slack_list_channels to confirm.{bot_note}"}


async def slack_list_channels(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    client, error = _client_or_error(account)
    if error:
        return error
    try:
        result = await client.conversations_list(
            types="public_channel,private_channel,mpim,im", exclude_archived=True, limit=200,
        )
    except SlackApiError as exc:
        return {"text": f"Slack API error: {exc.response.get('error', str(exc))}", "is_error": True}
    rows = []
    for ch in result.get("channels", []):
        kind = "dm" if ch.get("is_im") else "group_dm" if ch.get("is_mpim") else "private_channel" if ch.get("is_private") else "channel"
        rows.append({"id": ch["id"], "name": ch.get("name") or ch.get("user") or ch["id"], "kind": kind})
    return {"text": str(rows)}


async def slack_find_channel(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    client, error = _client_or_error(account)
    if error:
        return error
    query = str(args["query"]).strip()
    if not query:
        return {"text": 'slack_find_channel needs "query".', "is_error": True}
    try:
        result = await client.conversations_list(
            types="public_channel,private_channel,mpim,im", exclude_archived=True, limit=200,
        )
    except SlackApiError as exc:
        return {"text": f"Slack API error: {exc.response.get('error', str(exc))}", "is_error": True}
    rows = []
    for ch in result.get("channels", []):
        kind = "dm" if ch.get("is_im") else "group_dm" if ch.get("is_mpim") else "private_channel" if ch.get("is_private") else "channel"
        rows.append({"id": ch["id"], "name": ch.get("name") or ch.get("user") or ch["id"], "kind": kind})
    matches = await find_by_name(query, rows)
    return {"text": str(matches)}


async def _resolve_slack_target(client: AsyncWebClient, raw: str) -> tuple[str | None, dict[str, Any] | None]:
    """A conversation id as given (channel/DM/group-DM -- C.../D.../G...,
    Slack's own id prefixes), OR -- when `raw` is a user id or an email
    instead -- the DM channel with that person, opened cold if there isn't
    one yet. (channel_id, None) on success, or (None, error envelope).

    Per explicit instruction (2026-10-16), after a real incident parallel to
    the Telegram one (telegram_plugin.py's _resolve_chat): resolution used
    to cover only conversations already surfaced by conversations.list --
    someone Caroline had never DMed before had no path at all, even though
    Slack's own conversations.open (scope im:write) opens a DM with anyone
    in the workspace with no prior message, and users.lookupByEmail (scope
    users:read.email) finds a member by email with no prior contact needed
    either -- the same "reachable cold" guarantee Telegram's get_entity and
    WhatsApp's bare-phone-number send already had."""
    raw = raw.strip()
    if raw[:1] in ("C", "D", "G") and raw[1:].isalnum():
        return raw, None
    try:
        if raw[:1] == "U" and raw[1:].isalnum():
            user_id = raw
        elif "@" in raw:
            looked_up = await client.users_lookupByEmail(email=raw)
            user_id = looked_up["user"]["id"]
        else:
            return None, {
                "text": f'"{raw}" isn\'t a conversation id, a Slack user id, or an email -- use slack_find_person '
                "to look someone up by name first, or pass their email/user id directly.",
                "is_error": True,
            }
        opened = await client.conversations_open(users=[user_id])
        return opened["channel"]["id"], None
    except SlackApiError as exc:
        return None, {"text": f"Slack API error resolving \"{raw}\": {exc.response.get('error', str(exc))}", "is_error": True}


async def slack_find_person(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    client, error = _client_or_error(account)
    if error:
        return error
    query = str(args["query"]).strip()
    if not query:
        return {"text": 'slack_find_person needs "query".', "is_error": True}
    try:
        # Every page, until Slack says there are no more (2026-10-23: one
        # page only, so people past it were never found in a big workspace).
        members: list[dict[str, Any]] = []
        cursor = None
        while True:
            page = await client.users_list(cursor=cursor)
            members.extend(page.get("members") or [])
            cursor = (page.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
    except SlackApiError as exc:
        return {"text": f"Slack API error: {exc.response.get('error', str(exc))}", "is_error": True}
    rows = []
    for u in members:
        if u.get("deleted") or u.get("is_bot") or u.get("id") == "USLACKBOT":
            continue
        profile = u.get("profile") or {}
        rows.append({
            "id": u["id"],
            "name": profile.get("real_name") or profile.get("display_name") or u.get("name") or u["id"],
            "email": profile.get("email"),
        })
    matches = await find_by_name(query, rows)
    return {"text": str(matches)}


def _person_row(user: dict[str, Any]) -> dict[str, Any]:
    """One Slack user's profile as the workspace shows it (2026-10-23):
    names, title, email, phone, time zone, status, flags."""
    profile = user.get("profile") or {}
    row = {
        "id": user.get("id"), "username": user.get("name"), "realName": profile.get("real_name"),
        "displayName": profile.get("display_name"), "title": profile.get("title"), "email": profile.get("email"),
        "phone": profile.get("phone"), "timeZone": user.get("tz"), "status": profile.get("status_text"),
        "isBot": user.get("is_bot") or None, "isAdmin": user.get("is_admin") or None, "deleted": user.get("deleted") or None,
    }
    return {key: value for key, value in row.items() if value not in (None, "")}


async def slack_get_info(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    client, error = _client_or_error(account)
    if error:
        return error
    who = str(args.get("who") or "").strip()
    if not who:
        return {"text": 'slack_get_info needs "who": a user id or an email.', "is_error": True}
    try:
        result = await (client.users_lookupByEmail(email=who) if "@" in who else client.users_info(user=who))
    except SlackApiError as exc:
        return {"text": f"Slack API error: {exc.response.get('error', str(exc))}", "is_error": True}
    log_event("plugin:slack", "get_info", account=account)
    return {"text": str(_person_row(result.get("user") or {}))}


async def slack_list_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    client, error = _client_or_error(account)
    if error:
        return error
    channel = str(args.get("channel") or "").strip()
    if not channel:
        return {"text": 'slack_list_members needs "channel" (its id).', "is_error": True}
    try:
        member_ids: list[str] = []
        cursor = None
        while True:   # every page, until Slack says there are no more
            page = await client.conversations_members(channel=channel, cursor=cursor)
            member_ids.extend(page.get("members") or [])
            cursor = (page.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        users: dict[str, dict[str, Any]] = {}
        cursor = None
        while True:
            page = await client.users_list(cursor=cursor)
            users.update({u["id"]: u for u in page.get("members") or []})
            cursor = (page.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
    except SlackApiError as exc:
        return {"text": f"Slack API error: {exc.response.get('error', str(exc))}", "is_error": True}
    rows = [_person_row(users[member_id]) if member_id in users else {"id": member_id} for member_id in member_ids]
    log_event("plugin:slack", "list_members", account=account, count=len(rows))
    included, skipped = cap_batch(rows, lambda r: str(r), lambda r: str(r.get("id")))
    lines = [f"{len(rows)} member(s): {included}"]
    if skipped:
        lines.append(skipped_note(skipped, 200_000, "Look up the ones you need with slack_get_info."))
    return {"text": "\n\n".join(lines)}


async def slack_send_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    client, error = _client_or_error(account)
    if error:
        return error
    channel, error = await _resolve_slack_target(client, str(args["channel"]).strip())
    if error:
        return error
    text = str(args["text"])
    try:
        await client.chat_postMessage(channel=channel, text=text)
    except SlackApiError as exc:
        return {"text": f"Slack API error: {exc.response.get('error', str(exc))}", "is_error": True}
    return {"text": f"Sent to {channel}."}


async def slack_search_messages(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    account, error = _account_or_error(args)
    if error:
        return error
    client, error = _client_or_error(account)
    if error:
        return error
    query = str(args["query"]).strip()
    channel = args.get("channel")
    count = min(int(args.get("limit") or 20), 200)
    try:
        if channel:
            # A specific channel's own recent history, filtered client-side --
            # search.messages' own "in:" operator needs a channel NAME, not
            # the ID this plugin otherwise deals in exclusively (see
            # slack_send_message's own doc comment on why IDs, not names).
            result = await client.conversations_history(channel=str(channel).strip(), limit=200)
            msgs = [m for m in result.get("messages", []) if query.lower() in (m.get("text") or "").lower()][:count]
            rows = [{"ts": m.get("ts"), "user": m.get("user"), "text": m.get("text")} for m in msgs]
        else:
            # search.messages is a user-token-only Slack API -- a bot
            # token (account="self") has no equivalent at all.
            if account == "self":
                return {"text": 'Workspace-wide search needs account="owner" -- Slack has no bot-token search API.', "is_error": True}
            result = await client.search_messages(query=query, count=count)
            matches = (result.get("messages") or {}).get("matches", [])
            rows = [
                {"channel": m.get("channel", {}).get("id"), "channelName": m.get("channel", {}).get("name"), "ts": m.get("ts"), "user": m.get("user"), "text": m.get("text")}
                for m in matches
            ]
    except SlackApiError as exc:
        return {"text": f"Slack API error: {exc.response.get('error', str(exc))}", "is_error": True}
    # Defensive cap (2026-10-16, full-plugin context-overflow audit): count is bounded but
    # each message's own text was untruncated.
    for r in rows:
        if isinstance(r.get("text"), str):
            r["text"], _note = truncate(r["text"])
    return {"text": str(rows)}


def _usage_instructions() -> str:
    return (
        "Two accounts, same split as Telegram's: `account=\"self\"` (default) is Caroline's own separate "
        "Slack bot identity -- read/reply there freely, no extra permission needed, but it only sees "
        "channels/DMs the bot itself was invited to. `account=\"owner\"` acts as the user's own Slack account "
        "(their real DMs and every channel they belong to) -- read freely, but only send as them when they've "
        "explicitly asked for that specific message. `channel` everywhere here is the raw Slack conversation "
        "ID (e.g. \"C0123ABCD\" for a channel, \"D0123ABCD\" for a DM) -- always use the EXACT id from "
        "slack_list_channels or from a proactive new-message notification, never a guessed #name or @user, "
        "same reasoning as every other messenger/channel integration in this codebase: a bare name is "
        "ambiguous and a wrong guess sends to the wrong place silently. The one exception is "
        "slack_send_message, whose `channel` also accepts a Slack USER id or email straight from "
        "slack_find_person -- that opens a DM cold, with nobody needing to have messaged first. slack_login opens the user's own "
        "browser to Slack's real login/consent screen (a normal OAuth flow, requesting both identities at "
        "once) -- call it only when the user has actually asked to connect Slack, never on your own "
        "initiative, and tell them to watch for the browser window that opens. Workspace-wide search "
        "(slack_search_messages without `channel`) only works with account=\"owner\" -- Slack has no "
        "bot-token search API at all."
    )


PLUGIN = Plugin(
    name="slack",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "slack_login",
            "Connects Caroline to Slack: opens the user's own browser to Slack's real login/consent screen "
            "(normal OAuth, no tokens to copy/paste) -- requests both Caroline's own bot identity and the "
            "owner's own account in one authorization. Waits for them to approve, then saves whichever "
            "token(s) come back, encrypted. Call this only when the user has explicitly asked to connect Slack.",
            {}, slack_login,
        ),
        PluginTool(
            "slack_list_channels",
            "Lists every channel, private channel, group DM and 1:1 DM an account's Slack identity belongs "
            "to (or, for \"self\", was invited to), each with its raw conversation id -- the id to use for "
            "slack_send_message/slack_search_messages. `account`: \"self\" (default) or \"owner\".",
            {"account": str | None}, slack_list_channels,
        ),
        PluginTool(
            "slack_find_channel",
            "Finds the channel/DM(s) matching a name/description, by MEANING (transliteration, diminutives, "
            "typos, word order) -- never exact text. Use this instead of slack_list_channels whenever you're "
            "looking for one specific channel/person rather than browsing. Returns the same row shape as "
            "slack_list_channels, only the ones that actually match -- possibly empty if genuinely nothing "
            "fits. `account`: \"self\" (default) or \"owner\".",
            {"query": str, "account": str | None}, slack_find_channel,
        ),
        PluginTool(
            "slack_find_person",
            "Finds workspace member(s) matching a name/description, by MEANING (transliteration, diminutives, "
            "typos) -- never exact text. Returns each match's Slack user id and email, either of which "
            "slack_send_message accepts directly to message them, even if you've never DMed them before. "
            "`account`: \"self\" (default) or \"owner\".",
            {"query": str, "account": str | None}, slack_find_person,
        ),
        PluginTool(
            "slack_get_info",
            "One Slack user's profile as the workspace shows it: id, username, real and display name, job "
            "title, email, phone, time zone, status, bot/admin flags. `who` is a Slack user id (from "
            "slack_find_person or a message's `user`) or an email. Reads only. `account`: \"self\" (default) or "
            "\"owner\".",
            {"who": str, "account": str | None}, slack_get_info,
        ),
        PluginTool(
            "slack_list_members",
            "Lists every member of a Slack channel with the same profile fields as slack_get_info. `channel` is "
            "the channel id. `account`: \"self\" (default) or \"owner\".",
            {"channel": str, "account": str | None}, slack_list_members,
        ),
        PluginTool(
            "slack_send_message",
            "Sends a message to a Slack channel or DM. `channel` is the exact conversation id (see "
            "slack_list_channels/slack_find_channel), OR a Slack user id or email from slack_find_person -- "
            "either opens a DM with that person on the spot, no prior conversation needed. `account`: "
            "\"self\" (default) or \"owner\" -- only send as \"owner\" when the user has explicitly asked for "
            "this specific message.",
            {"channel": str, "text": str, "account": str | None}, slack_send_message,
        ),
        PluginTool(
            "slack_search_messages",
            "Searches Slack messages matching `query`. Without `channel`, searches across the whole "
            "workspace (Slack's own search.messages, account=\"owner\" only -- no bot-token equivalent "
            "exists). With `channel` (a conversation id), searches that conversation's own recent history "
            "instead (works for either account). `limit` caps how many results come back (default 20). "
            "`account`: \"self\" (default) or \"owner\".",
            {"query": str, "channel": str | None, "limit": int | None, "account": str | None}, slack_search_messages,
        ),
    ],
)


# Discovery tools (2026-11-30): search, join, leave, read a post with its thread -- app/plugins/messenger_discovery.py.
from app import slack_discord_finding as _finding
from app.plugins import messenger_discovery as _md


def _slack(account: str) -> AsyncWebClient:
    client, error = _client_or_error(account)
    if error:
        raise ValueError(error["text"])
    return client


async def _sl_find_my_chats(account: str, query: str, limit: int) -> Any:
    return await _finding.slack_find_my_chats(_slack(account), query)


async def _sl_search_messages(account: str, query: str, limit: int) -> Any:
    if account == "self":
        raise ValueError('Slack searches message text only with the owner\'s own token (account="owner"); a bot token has no search API.')
    result = await _slack(account).search_messages(query=query, count=min(limit, 100))
    return [{"channel": m.get("channel", {}).get("id"), "channelName": m.get("channel", {}).get("name"), "ts": m.get("ts"),
             "user": m.get("user"), "text": (m.get("text") or "")[:600], "link": m.get("permalink")}
            for m in (result.get("messages") or {}).get("matches", [])]


async def _sl_search_public(account: str, query: str, limit: int) -> Any:
    return await _finding.slack_search_public(_slack(account), query, limit)


async def _sl_join(account: str, target: str) -> str:
    return await _finding.slack_join(_slack(account), target)


async def _sl_leave(account: str, target: str) -> str:
    return await _finding.slack_leave(_slack(account), target)


async def _sl_read_post(account: str, target: str, with_comments: bool, limit: int) -> Any:
    return await _finding.slack_read_post(_slack(account), target, with_comments, limit)


_CAPS = _md.Capabilities(
    label="Slack",
    accounts=lambda: [a for a in ACCOUNTS if get_token_for_account(WORKSPACE_DIR, a)],
    find_my_chats=_sl_find_my_chats,
    search_messages=_sl_search_messages,
    search_public=_sl_search_public,
    join=_sl_join,
    leave=_sl_leave,
    read_post=_sl_read_post,
    errors=(ValueError, SlackApiError),
    refusals={"public": "Slack lists the public channels of this workspace only; people and other workspaces are not searchable from here"},
    valid_account=lambda account: account in ACCOUNTS,
    default_account=DEFAULT_ACCOUNT,
)
PLUGIN.tools.extend(_md.make_tools("slack", _CAPS))
