"""Slack and Discord: search beyond one's own channels, join, leave, read a post with its thread (2026-11-30).

Both have real APIs, so nothing here drives a page. What the API does not allow is said in words by the caller
(app/plugins/messenger_discovery.py): Slack search needs the owner's token; a Discord bot cannot join a server."""

from __future__ import annotations

import re
from typing import Any

from app.plugins.messenger_search import find_by_name

_SLACK_LINK = re.compile(r"/archives/([A-Z0-9]+)/p(\d{10})(\d{6})(?:\?[^ ]*thread_ts=(\d+\.\d+))?")
_DISCORD_LINK = re.compile(r"discord(?:app)?\.com/channels/(\d+|@me)/(\d+)(?:/(\d+))?")


def parse_slack_link(target: str) -> tuple[str, str, str | None] | None:
    """(channel id, message ts, thread ts) of a Slack permalink, else None."""
    if m := _SLACK_LINK.search(target or ""):
        return m.group(1), f"{m.group(2)}.{m.group(3)}", m.group(4)
    return None


def parse_discord_link(target: str) -> tuple[int, int | None] | None:
    """(channel id, message id or None) of a Discord link, else None."""
    if m := _DISCORD_LINK.search(target or ""):
        return int(m.group(2)), int(m.group(3)) if m.group(3) else None
    return None


# -- Slack: `client` is a slack_sdk AsyncWebClient ---------------------------------------------------------------

async def slack_channels(client: Any, public_only: bool = False) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor = None
    for _ in range(10):
        result = await client.conversations_list(types="public_channel" if public_only else "public_channel,private_channel,mpim,im",
                                                 exclude_archived=True, limit=1000, cursor=cursor)
        for ch in result.get("channels", []):
            kind = "dm" if ch.get("is_im") else "group_dm" if ch.get("is_mpim") else "private_channel" if ch.get("is_private") else "channel"
            rows.append({"id": ch["id"], "name": ch.get("name") or ch.get("user") or ch["id"], "kind": kind,
                         "member": bool(ch.get("is_member", True)), "topic": (ch.get("topic") or {}).get("value", ""),
                         "purpose": (ch.get("purpose") or {}).get("value", ""), "members": ch.get("num_members")})
        cursor = (result.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
    return rows


async def slack_find_my_chats(client: Any, query: str) -> list[dict[str, Any]]:
    rows = [r for r in await slack_channels(client) if r["member"]]
    return await find_by_name(query, [{"id": r["id"], "name": r["name"], "kind": r["kind"]} for r in rows])


async def slack_search_public(client: Any, query: str, limit: int) -> list[dict[str, Any]]:
    """Public channels of the workspace this account is NOT in, by meaning of name, topic or purpose."""
    outside = [r for r in await slack_channels(client, public_only=True) if not r["member"]]
    shown = [{**r, "name": r["name"], "text": f'{r["name"]} {r["topic"]} {r["purpose"]}'} for r in outside]
    matches = await find_by_name(query, shown, name_field="text")
    return [{k: v for k, v in r.items() if k not in ("text", "member") and v not in ("", None)} for r in matches][:limit]


async def slack_resolve_channel(client: Any, target: str) -> str:
    """A channel id as given, a #name, or a permalink's channel."""
    link = parse_slack_link(target)
    if link:
        return link[0]
    text = target.strip().lstrip("#")
    if re.fullmatch(r"[CDG][A-Z0-9]{6,}", text):
        return text
    for r in await slack_channels(client):
        if r["name"].lower() == text.lower():
            return r["id"]
    raise ValueError(f'no channel named "{text}" is visible to this account')


async def slack_join(client: Any, target: str) -> str:
    channel = await slack_resolve_channel(client, target)
    result = await client.conversations_join(channel=channel)
    name = (result.get("channel") or {}).get("name") or channel
    return f"Joined #{name}."


async def slack_leave(client: Any, target: str) -> str:
    channel = await slack_resolve_channel(client, target)
    await client.conversations_leave(channel=channel)
    return f"Left {channel}."


async def slack_read_post(client: Any, target: str, with_comments: bool, limit: int) -> Any:
    link = parse_slack_link(target)
    if link is None:
        raise ValueError("target must be a Slack message link (https://<workspace>.slack.com/archives/<channel>/p<number>).")
    channel, ts, thread_ts = link
    limit = max(1, min(limit, 200))
    if with_comments:
        result = await client.conversations_replies(channel=channel, ts=thread_ts or ts, limit=limit)
        messages = result.get("messages", [])
    else:
        result = await client.conversations_history(channel=channel, latest=ts, oldest=ts, inclusive=True, limit=1)
        messages = result.get("messages", [])
    return {"channel": channel, "messages": [{"ts": m.get("ts"), "user": m.get("user"), "text": m.get("text")} for m in messages]}


# -- Discord: `client` is the live discord.Client -----------------------------------------------------------------

def discord_find_members(client: Any, query: str, limit: int) -> list[dict[str, Any]]:
    """People in the servers the bot is in whose name or nickname contains the text."""
    needle = query.strip().lower()
    out = []
    for guild in client.guilds:
        for member in guild.members:
            names = [str(member), getattr(member, "display_name", ""), getattr(member, "nick", "") or ""]
            if any(needle in n.lower() for n in names if n):
                out.append({"id": member.id, "name": str(member), "displayName": getattr(member, "display_name", None), "server": guild.name})
                if len(out) >= limit:
                    return out
    return out


def _guild_named(client: Any, target: str) -> Any:
    text = target.strip()
    for guild in client.guilds:
        if text == str(guild.id) or text.lower() == guild.name.lower():
            return guild
    raise ValueError(f'the bot is not in a server "{text}"')


async def discord_leave(client: Any, target: str) -> str:
    guild = _guild_named(client, target)
    await guild.leave()
    return f'Left the server "{guild.name}".'


async def discord_read_post(client: Any, target: str, with_comments: bool, limit: int) -> Any:
    """A message by its link (right-click > Copy Message Link) and, as its comments, the thread started from it."""
    link = parse_discord_link(target)
    if link is None or link[1] is None:
        raise ValueError("target must be a Discord message link (https://discord.com/channels/<server>/<channel>/<message>).")
    channel_id, message_id = link
    channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
    message = await channel.fetch_message(message_id)
    result: dict[str, Any] = {"id": message.id, "author": str(message.author), "createdAt": message.created_at.isoformat(), "text": message.content}
    if with_comments:
        thread = getattr(message, "thread", None) or client.get_channel(message.id)
        rows = []
        if thread is not None and hasattr(thread, "history"):
            async for m in thread.history(limit=max(1, min(limit, 200)), oldest_first=True):
                rows.append({"id": m.id, "author": str(m.author), "text": m.content})
            result["comments"] = rows
        else:
            async for m in channel.history(limit=max(1, min(limit, 200)), after=message, oldest_first=True):
                if getattr(getattr(m, "reference", None), "message_id", None) == message.id:
                    rows.append({"id": m.id, "author": str(m.author), "text": m.content})
            result["comments"] = rows
            result["commentsNote"] = "no thread was started from this message; these are the replies to it in the channel"
    return result
