"""Finding, joining, leaving and reading what a Telegram account does not have yet (2026-11-30).

The tools used to reach only chats the account already had. Everything here goes through Telegram's own search, links
and invites: public search of people, channels and groups; search of messages across every chat; join by @name, link or
invite; leave; read one post with the comments under it. Link parsing is pure and has its own tests; the calls take the
live client as an argument."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.telegram_channel import entity_fields

_NAME = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")
_HASH = re.compile(r"^[A-Za-z0-9_-]{10,}$")
RESERVED = {"s", "c", "joinchat", "addlist", "share", "iv", "proxy", "socks", "addstickers", "setlanguage", "login", "boost"}
MAX_ROWS = 50


@dataclass
class Target:
    kind: str                 # "username" | "invite" | "chat_id" | "private_channel"
    value: Any                # the name without "@", the invite hash, the chat id, or the internal channel id
    post: int | None = None   # the message id when the address names one post


def parse_target(raw: str) -> Target | None:
    """What an address names, or None when it is not an address: @name, name, t.me/name[/post], t.me/s/name/post,
    t.me/+hash, t.me/joinchat/hash, t.me/c/channel/post, tg://join?invite=hash, tg://resolve?domain=name&post=n,
    or a numeric chat id."""
    text = (raw or "").strip()
    if not text:
        return None
    if re.fullmatch(r"-?\d{3,}", text):
        return Target("chat_id", int(text))
    if text.startswith("tg:"):
        parsed = urlparse(text)
        query = parse_qs(parsed.query)
        if parsed.netloc == "join" and query.get("invite"):
            return Target("invite", query["invite"][0])
        if parsed.netloc == "resolve" and query.get("domain"):
            post = query.get("post", [""])[0]
            return Target("username", query["domain"][0], int(post) if post.isdigit() else None)
        return None
    if re.match(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/", text, re.IGNORECASE):
        path = urlparse(text if "//" in text else "https://" + text).path.strip("/")
        parts = [p for p in path.split("/") if p]
        if parts and parts[0] == "s":
            parts = parts[1:]
        if not parts:
            return None
        head = parts[0]
        if head.startswith("+") and _HASH.match(head[1:]):
            return Target("invite", head[1:])
        if head == "joinchat" and len(parts) > 1 and _HASH.match(parts[1]):
            return Target("invite", parts[1])
        if head == "c" and len(parts) > 1 and parts[1].isdigit():
            return Target("private_channel", int(parts[1]), int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None)
        if head in RESERVED or not _NAME.match(head):
            return None
        return Target("username", head, int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None)
    match = _NAME.match(text)
    if match:
        return Target("username", match.group(1))
    return None


def _row(entity: Any) -> dict[str, Any]:
    return {k: v for k, v in entity_fields(entity).items() if v not in (None, "", [])}


async def search(client: Any, query: str, scope: str, limit: int = 20) -> list[dict[str, Any]]:
    """scope "public": people, channels and groups anywhere on Telegram; "messages": messages of every chat the account
    is in, and of public channels. "my_chats" is the account's own list and is not handled here."""
    limit = max(1, min(int(limit or 20), MAX_ROWS))
    if scope == "public":
        from telethon.tl.functions.contacts import SearchRequest

        found = await client(SearchRequest(q=query, limit=limit))
        entities = [*(found.chats or []), *(found.users or [])]
        return [_row(e) for e in entities][:limit]
    from telethon.tl.functions.messages import SearchGlobalRequest
    from telethon.tl.types import InputMessagesFilterEmpty, InputPeerEmpty

    found = await client(SearchGlobalRequest(q=query, filter=InputMessagesFilterEmpty(), min_date=None, max_date=None,
                                             offset_rate=0, offset_peer=InputPeerEmpty(), offset_id=0, limit=limit))
    chats = {getattr(c, "id", None): c for c in [*(found.chats or []), *(found.users or [])]}
    rows = []
    for m in found.messages or []:
        peer = getattr(m, "peer_id", None)
        peer_id = getattr(peer, "channel_id", None) or getattr(peer, "chat_id", None) or getattr(peer, "user_id", None)
        chat = chats.get(peer_id)
        rows.append({"chat": _row(chat) if chat is not None else {"id": peer_id}, "messageId": m.id,
                     "date": m.date.isoformat() if getattr(m, "date", None) else None,
                     "text": (getattr(m, "message", "") or "")[:600]})
    return rows


async def entity_of(client: Any, target: Target) -> Any:
    if target.kind == "private_channel":
        from telethon.tl.types import PeerChannel

        return await client.get_entity(PeerChannel(target.value))
    return await client.get_entity(target.value)


async def join(client: Any, target: Target) -> str:
    """Joins what `target` names; returns what was joined, in words. Raises ValueError for what cannot be joined."""
    if target.kind == "invite":
        from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest

        info = await client(CheckChatInviteRequest(target.value))
        title = getattr(info, "title", None) or getattr(getattr(info, "chat", None), "title", None) or "the chat"
        if type(info).__name__ == "ChatInviteAlready":
            return f'Already a member of "{title}".'
        await client(ImportChatInviteRequest(target.value))
        if getattr(info, "request_needed", False):
            return f'Asked to join "{title}": the admins must approve the request first.'
        return f'Joined "{title}".'
    if target.kind == "private_channel":
        raise ValueError("a link of the form t.me/c/... works only for members and cannot be used to join: ask for the "
                         "channel's public @name or an invite link")
    from telethon.tl.functions.channels import JoinChannelRequest
    from telethon.tl.types import Channel

    entity = await entity_of(client, target)
    if not isinstance(entity, Channel):
        raise ValueError("this is a person or a small group, not a channel or supergroup: it cannot be joined by name; "
                         "message them, or use an invite link")
    await client(JoinChannelRequest(entity))
    return f'Joined "{getattr(entity, "title", None) or target.value}".'


async def leave(client: Any, target: Target) -> str:
    entity = await entity_of(client, target)
    await client.delete_dialog(entity)
    return f'Left "{getattr(entity, "title", None) or getattr(entity, "first_name", None) or target.value}".'


async def read_post(client: Any, target: Target, with_comments: bool, limit: int = 50) -> dict[str, Any]:
    """One post of a channel and, when asked, the comments under it (the replies in its discussion group)."""
    if target.post is None:
        raise ValueError("the address names no post: use a link like t.me/<channel>/<number>")
    entity = await entity_of(client, target)
    post = await client.get_messages(entity, ids=target.post)
    if post is None:
        raise ValueError("that post does not exist or this account cannot see it")
    result: dict[str, Any] = {"channel": _row(entity), "id": post.id,
                              "date": post.date.isoformat() if getattr(post, "date", None) else None,
                              "text": getattr(post, "raw_text", "") or "",
                              "replies": getattr(getattr(post, "replies", None), "replies", None)}
    if with_comments:
        comments = []
        try:
            async for m in client.iter_messages(entity, reply_to=target.post, limit=max(1, min(int(limit), 200))):
                comments.append({"id": m.id, "from": _row(getattr(m, "sender", None)) or {"id": m.sender_id},
                                 "date": m.date.isoformat() if getattr(m, "date", None) else None,
                                 "text": getattr(m, "raw_text", "") or ""})
        except Exception as exc:  # noqa: BLE001 -- a channel without comments answers with an error
            result["commentsNote"] = f"no comments could be read: {exc}"
        result["comments"] = comments
    return result
