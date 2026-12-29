"""Ratatosk is SquirrelWisdom's calls service: conference rooms (portal/conf.html), made with the session of a
SquirrelWisdom account. Writing to people is Delta Chat (app/delta_chat.py)."""

from __future__ import annotations

import base64
import os
from typing import Any

import httpx

from app.http_tls import ssl_context


class RatatoskError(Exception):
    pass


# Ratatosk's video conferences (portal/conf.html): the page asks the conference token service for a room with the
# same v2 session, and the room's address is the page with ?room=. "r:<id>" is a free meeting anyone with an SW
# account can join by the link (its creator hosts); "g:<groupId>" is the conference of a Ratatosk conversation, joined
# by its members, hosted by its admins -- it needs no creation call, the token service resolves it on join.
CONFERENCE_API_URL = "https://vconf.partners.solutions/livekit"
CONFERENCE_PAGE_URL = "https://www.squirrelwisdom.com/portal/conf.html"


def conference_link(room: str) -> str:
    """`room` may carry the key of the meeting as "r:<id>#<key>": it goes after '#' in the link, which a browser never
    sends to a server."""
    from urllib.parse import quote

    room, _, key = room.partition("#")
    return f"{CONFERENCE_PAGE_URL}?room={quote(room, safe='')}" + (f"#k={key}" if key else "")


async def create_conference(session: str) -> str:
    """Creates a free meeting room and returns its key ("r:<id>"), exactly as conf.html's own "New meeting" does."""
    async with httpx.AsyncClient(verify=ssl_context(), timeout=30.0) as client:
        res = await client.post(f"{CONFERENCE_API_URL}/conf/rooms", json={"session": session, "e2ee": True})
    try:
        data = res.json()
    except ValueError:
        data = {}
    if res.status_code != 200 or not isinstance(data.get("room"), str) or not data["room"]:
        raise RatatoskError(f"conference room was not created: HTTP {res.status_code} {data.get('detail') or res.text[:200]}")
    return data["room"] + "#" + base64.urlsafe_b64encode(os.urandom(32)).decode("ascii").rstrip("=")
