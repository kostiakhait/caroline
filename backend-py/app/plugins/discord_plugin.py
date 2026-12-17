"""discord -- LLM-facing tools over app/discord_channel.py's Discord
connection. Third of the planned messenger integrations
(docs/MESSENGER_INTEGRATIONS_PLAN.md, 2026-10-06).

Bot-only, unlike Slack/Telegram -- see discord_channel.py's own doc
comment for why a personal-account self-bot isn't an option here. Sees
only servers/DMs the bot was explicitly invited to, not the user's own
full account.
"""

from __future__ import annotations

from typing import Any

import discord

from app.discord_channel import get_live_client, has_discord_token, set_discord_token
from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR
from app.context_cap import cap_batch, skipped_note, truncate
from app.plugins.loader import Plugin, PluginTool
from app.plugins.messenger_search import find_by_name


async def discord_set_token(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    token = str(args["token"]).strip()
    if not token:
        return {"text": "token is required.", "is_error": True}
    set_discord_token(WORKSPACE_DIR, token)
    return {
        "text": "Discord bot token saved (encrypted). Two things to check if it doesn't come up within a few "
        "seconds: the bot must be invited to at least one server (OAuth2 > URL Generator, \"bot\" scope), and "
        "\"Message Content Intent\" must be enabled for it (Developer Portal > Bot tab) -- without that toggle "
        "the bot connects but can't read any message text at all."
    }


async def discord_list_channels(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    client = get_live_client()
    if client is None:
        return {"text": "Discord isn't connected yet -- use discord_set_token first.", "is_error": True}
    rows = []
    for guild in client.guilds:
        for channel in guild.text_channels:
            rows.append({"id": channel.id, "name": f"{guild.name}#{channel.name}", "kind": "channel"})
    for dm in client.private_channels:
        if isinstance(dm, discord.DMChannel) and dm.recipient is not None:
            rows.append({"id": dm.id, "name": f"DM: {dm.recipient}", "kind": "dm"})
    return {"text": str(rows)}


async def discord_find_channel(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    client = get_live_client()
    if client is None:
        return {"text": "Discord isn't connected yet -- use discord_set_token first.", "is_error": True}
    query = str(args["query"]).strip()
    if not query:
        return {"text": 'discord_find_channel needs "query".', "is_error": True}
    rows = []
    for guild in client.guilds:
        for channel in guild.text_channels:
            rows.append({"id": channel.id, "name": f"{guild.name}#{channel.name}", "kind": "channel"})
    for dm in client.private_channels:
        if isinstance(dm, discord.DMChannel) and dm.recipient is not None:
            rows.append({"id": dm.id, "name": f"DM: {dm.recipient}", "kind": "dm"})
    matches = await find_by_name(query, rows)
    return {"text": str(matches)}


async def _resolve_discord_target(client: Any, raw: str) -> tuple[Any, dict[str, Any] | None]:
    """A channel object for the given id as given (channel or existing DM),
    OR -- when the id is a Discord USER id instead -- the DM channel with
    that person, opened cold if there isn't one yet. (channel, None) on
    success, or (None, error envelope).

    Per explicit instruction (2026-10-16), after a real incident parallel to
    Telegram's own _resolve_chat and Slack's own _resolve_slack_target:
    resolution used to cover only channels/DMs already surfaced by
    discord_list_channels -- a guild member Caroline had never DMed before
    had no path at all, even though discord.py's own fetch_user()+
    create_dm() opens a DM cold with anyone sharing a guild with the bot, no
    prior message needed (the bot needing no new permission for this -- any
    bot that can message in a guild can already DM its members)."""
    try:
        target_id = int(raw)
    except (TypeError, ValueError):
        return None, {
            "text": "channel must be the numeric channel/DM/user id from discord_list_channels, discord_find_member, or a proactive notification.",
            "is_error": True,
        }
    channel = client.get_channel(target_id)
    if channel is not None:
        return channel, None
    try:
        return await client.fetch_channel(target_id), None
    except discord.DiscordException:
        pass
    try:
        user = await client.fetch_user(target_id)
    except discord.DiscordException as exc:
        return None, {"text": f"Couldn't find a channel or user at id {target_id}: {exc}", "is_error": True}
    try:
        return await user.create_dm(), None
    except discord.DiscordException as exc:
        return None, {"text": f"Couldn't open a DM with user {target_id}: {exc}", "is_error": True}


async def discord_find_member(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    client = get_live_client()
    if client is None:
        return {"text": "Discord isn't connected yet -- use discord_set_token first.", "is_error": True}
    query = str(args["query"]).strip()
    if not query:
        return {"text": 'discord_find_member needs "query".', "is_error": True}
    rows = []
    seen: set[int] = set()
    for guild in client.guilds:
        try:
            members = await guild.query_members(query=query, limit=20)
        except discord.DiscordException:
            continue
        for member in members:
            if member.id in seen:
                continue
            seen.add(member.id)
            rows.append({"id": member.id, "name": f"{member.display_name} ({guild.name})", "username": str(member)})
    return {"text": str(rows)}


async def discord_send_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    client = get_live_client()
    if client is None:
        return {"text": "Discord isn't connected yet -- use discord_set_token first.", "is_error": True}
    channel, error = await _resolve_discord_target(client, str(args["channel"]))
    if error:
        return error
    await channel.send(str(args["text"]))
    return {"text": f"Sent to {channel.id}."}


async def discord_search_messages(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    client = get_live_client()
    if client is None:
        return {"text": "Discord isn't connected yet -- use discord_set_token first.", "is_error": True}
    try:
        channel_id = int(args["channel"])
    except (TypeError, ValueError):
        return {"text": "channel must be the numeric channel/DM id -- Discord has no bot-accessible cross-channel search.", "is_error": True}
    channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
    query = str(args["query"]).strip().lower()
    limit = min(int(args.get("limit") or 20), 200)
    rows = []
    async for m in channel.history(limit=200):
        if query in (m.content or "").lower():
            text, _note = truncate(m.content or "")
            rows.append({"id": m.id, "author": str(m.author), "authorId": m.author.id, "createdAt": m.created_at.isoformat(), "text": text})
            if len(rows) >= limit:
                break
    return {"text": str(rows)}


def _member_row(member: Any) -> dict[str, Any]:
    """One person as Discord shows them to the bot (2026-10-23)."""
    row = {"id": member.id, "username": str(member), "displayName": getattr(member, "display_name", None), "bot": member.bot or None}
    if isinstance(member, discord.Member):
        row.update({
            "server": member.guild.name, "nick": member.nick,
            "roles": [role.name for role in member.roles if not role.is_default()] or None,
            "joinedAt": member.joined_at.isoformat() if member.joined_at else None,
        })
    return {key: value for key, value in row.items() if value not in (None, "")}


async def discord_get_info(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """A Discord user's profile, and what each shared server says about them."""
    client = get_live_client()
    if client is None:
        return {"text": "Discord isn't connected yet -- use discord_set_token first.", "is_error": True}
    try:
        user_id = int(str(args.get("who") or "").strip())
    except ValueError:
        return {"text": "who must be a numeric Discord user id -- discord_find_member finds one by name.", "is_error": True}
    try:
        user = await client.fetch_user(user_id)
    except discord.DiscordException as exc:
        return {"text": f"Discord found no user {user_id}: {exc}", "is_error": True}
    info: dict[str, Any] = _member_row(user)
    info["createdAt"] = user.created_at.isoformat()
    memberships = [_member_row(member) for member in (guild.get_member(user_id) for guild in client.guilds) if member]
    if memberships:
        info["servers"] = memberships
    log_event("plugin:discord", "get_info", servers=len(memberships))
    return {"text": str(info)}


async def discord_list_members(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """The members of a server, or the people who can see one channel."""
    client = get_live_client()
    if client is None:
        return {"text": "Discord isn't connected yet -- use discord_set_token first.", "is_error": True}
    try:
        target_id = int(str(args.get("channel") or "").strip())
    except ValueError:
        return {"text": "channel must be a numeric channel or server id.", "is_error": True}
    guild = client.get_guild(target_id)
    if guild is not None:
        members = guild.members
    else:
        channel = client.get_channel(target_id)
        if channel is None:
            try:
                channel = await client.fetch_channel(target_id)
            except discord.DiscordException as exc:
                return {"text": f"Couldn't find a channel or server at id {target_id}: {exc}", "is_error": True}
        members = getattr(channel, "members", None) or getattr(channel, "recipients", None) or []
    rows = [_member_row(member) for member in members]
    log_event("plugin:discord", "list_members", count=len(rows))
    if not rows:
        return {"text": "Discord gave no member list here -- the bot may lack the Server Members intent, or see no one."}
    included, skipped = cap_batch(rows, lambda r: str(r), lambda r: str(r.get("id")))
    lines = [f"{len(rows)} member(s): {included}"]
    if skipped:
        lines.append(skipped_note(skipped, 200_000, "Look up the ones you need with discord_find_member."))
    return {"text": "\n\n".join(lines)}


def _usage_instructions() -> str:
    return (
        "A Discord BOT, not the user's own account (self-bots violate Discord's ToS -- see this plugin's own "
        "module doc comment) -- sees only servers it was invited to and DMs sent directly to it, never the "
        "user's full personal account. `channel` everywhere is the numeric channel/DM id from "
        "discord_list_channels or a proactive new-message notification -- except discord_send_message, which "
        "also accepts a guild member's user id straight from discord_find_member to DM them cold. "
        "discord_search_messages is per-channel "
        "only (Discord's bot API has no cross-channel search). discord_set_token is one-time setup -- call it "
        "only when the user has explicitly asked to connect a Discord bot, never on your own initiative."
    )


PLUGIN = Plugin(
    name="discord",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "discord_set_token",
            "One-time setup: saves a Discord bot token (encrypted), created by the user at "
            "discord.com/developers (New Application > Bot tab > Reset Token).",
            {"token": str}, discord_set_token,
        ),
        PluginTool(
            "discord_list_channels",
            "Lists every text channel in a server the bot has joined, plus any open DMs, each with its "
            "numeric id -- the id to use for discord_send_message/discord_search_messages.",
            {}, discord_list_channels,
        ),
        PluginTool(
            "discord_find_channel",
            "Finds the channel(s)/DM(s) matching a name/description, by MEANING (transliteration, diminutives, "
            "typos, word order) -- never exact text. Use this instead of discord_list_channels whenever you're "
            "looking for one specific channel/person rather than browsing. Returns the same row shape as "
            "discord_list_channels, only the ones that actually match -- possibly empty if genuinely nothing "
            "fits.",
            {"query": str}, discord_find_channel,
        ),
        PluginTool(
            "discord_find_member",
            "Finds guild member(s) whose name/username starts with `query` (Discord's own member-search, "
            "case-insensitive prefix match -- not full fuzzy matching). Returns each match's numeric user id, "
            "which discord_send_message accepts directly to DM them cold, even if you've never messaged them "
            "before.",
            {"query": str}, discord_find_member,
        ),
        PluginTool(
            "discord_get_info",
            "What Discord shows the bot about one user: numeric id, username, display name, bot flag, account "
            "creation date, and on every server shared with the bot their nickname, roles and join date. `who` "
            "is a numeric user id (from discord_find_member, a message's authorId or a notification). Discord "
            "gives bots no phone numbers or emails. Reads only.",
            {"who": str}, discord_get_info,
        ),
        PluginTool(
            "discord_list_members",
            "Lists the members of a server, or the people who can see one channel/DM, each with id, username, "
            "display name, nickname, roles. `channel` is a numeric server or channel id from "
            "discord_list_channels. A server's full list needs the bot's Server Members intent.",
            {"channel": str}, discord_list_members,
        ),
        PluginTool(
            "discord_send_message",
            "Sends a message to a Discord channel or DM, as the bot. `channel` is the exact numeric id of a "
            "channel/DM (discord_list_channels/discord_find_channel), OR a guild member's user id from "
            "discord_find_member -- that opens a DM with them on the spot, no prior conversation needed.",
            {"channel": str, "text": str}, discord_send_message,
        ),
        PluginTool(
            "discord_search_messages",
            "Searches one Discord channel's recent messages (up to the last 200) for `query`. `channel` is "
            "required -- see this plugin's own usage_instructions for why there's no cross-channel search.",
            {"channel": str, "query": str, "limit": int | None}, discord_search_messages,
        ),
    ],
)


# Discovery tools (2026-11-30): search, join, leave, read a post with its thread -- app/plugins/messenger_discovery.py.
from app import slack_discord_finding as _finding
from app.plugins import messenger_discovery as _md


def _discord() -> Any:
    client = get_live_client()
    if client is None:
        raise ValueError("Discord isn't connected yet -- use discord_set_token first.")
    return client


async def _dc_find_my_chats(account: str, query: str, limit: int) -> Any:
    client = _discord()
    rows = [{"id": c.id, "name": f"{g.name}#{c.name}", "kind": "channel"} for g in client.guilds for c in g.text_channels]
    rows += [{"id": dm.id, "name": f"DM: {dm.recipient}", "kind": "dm"} for dm in client.private_channels
             if isinstance(dm, discord.DMChannel) and dm.recipient is not None]
    return await find_by_name(query, rows)


async def _dc_search_public(account: str, query: str, limit: int) -> Any:
    return _finding.discord_find_members(_discord(), query, limit)


async def _dc_leave(account: str, target: str) -> str:
    return await _finding.discord_leave(_discord(), target)


async def _dc_read_post(account: str, target: str, with_comments: bool, limit: int) -> Any:
    return await _finding.discord_read_post(_discord(), target, with_comments, limit)


_CAPS = _md.Capabilities(
    label="Discord",
    accounts=lambda: ["bot"] if get_live_client() is not None else [],
    find_my_chats=_dc_find_my_chats,
    search_public=_dc_search_public,
    leave=_dc_leave,
    read_post=_dc_read_post,
    errors=(ValueError, discord.DiscordException),
    refusals={
        "messages": "Discord gives a bot no search across channels; discord_search_messages searches one channel (its 200 latest messages)",
        "join": "a bot cannot join a server by invite or link: the owner must add it with the bot's OAuth2 invite link (Developer Portal)",
    },
    valid_account=lambda account: account == "bot",
    default_account="bot",
)
PLUGIN.tools.extend(_md.make_tools("discord", _CAPS))
