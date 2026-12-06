"""Telegram: addresses are parsed, and search/join/leave/read answer plainly (fake client, no network)."""

import asyncio
from types import SimpleNamespace as NS

import pytest

from app import telegram_discovery as td
from app.plugins import telegram_plugin as plugin


@pytest.mark.parametrize("raw,kind,value,post", [
    ("@some_channel", "username", "some_channel", None),
    ("some_channel", "username", "some_channel", None),
    ("https://t.me/some_channel", "username", "some_channel", None),
    ("t.me/some_channel/123", "username", "some_channel", 123),
    ("https://t.me/s/some_channel/45", "username", "some_channel", 45),
    ("https://t.me/+AbCdEfGhIjKlM", "invite", "AbCdEfGhIjKlM", None),
    ("https://t.me/joinchat/AbCdEfGhIjKlM", "invite", "AbCdEfGhIjKlM", None),
    ("tg://join?invite=AbCdEfGhIjKlM", "invite", "AbCdEfGhIjKlM", None),
    ("tg://resolve?domain=some_channel&post=7", "username", "some_channel", 7),
    ("https://t.me/c/1234567/89", "private_channel", 1234567, 89),
    ("-1001234567", "chat_id", -1001234567, None),
])
def test_addresses(raw, kind, value, post):
    target = td.parse_target(raw)
    assert (target.kind, target.value, target.post) == (kind, value, post)


@pytest.mark.parametrize("raw", ["", "hi", "https://example.com/x", "t.me/", "https://t.me/addstickers/pack1"])
def test_not_addresses(raw):
    assert td.parse_target(raw) is None


class Client:
    def __init__(self, entity):
        self.entity = entity
        self.calls = []

    async def __call__(self, request):
        self.calls.append(type(request).__name__)
        return NS(title="Room", chat=None, request_needed=False)

    async def get_entity(self, value):
        return self.entity


def test_a_person_or_a_private_link_cannot_be_joined_and_says_why():
    with pytest.raises(ValueError, match="person or a small group"):
        asyncio.run(td.join(Client(NS(first_name="X")), td.parse_target("@some_person")))
    with pytest.raises(ValueError, match="only for members"):
        asyncio.run(td.join(Client(None), td.parse_target("t.me/c/1234567/8")))


def test_an_invite_is_checked_then_imported():
    client = Client(None)
    done = asyncio.run(td.join(client, td.parse_target("t.me/+AbCdEfGhIjKlM")))
    assert done == 'Joined "Room".' and client.calls == ["CheckChatInviteRequest", "ImportChatInviteRequest"]


def test_a_post_without_a_number_is_refused_and_the_tool_says_it(monkeypatch):
    monkeypatch.setattr(plugin, "app_configured", lambda: True)
    monkeypatch.setattr(plugin, "get_live_client", lambda account: Client(None))
    result = asyncio.run(plugin.telegram_read_post({"target": "@some_channel"}, None))
    assert result["is_error"] and "no post" in result["text"]
    result = asyncio.run(plugin.telegram_join({"target": "hi"}, None))
    assert result["is_error"] and "target must be" in result["text"]


def test_the_search_tool_names_where_it_looked_and_says_when_nothing_was_found(monkeypatch):
    monkeypatch.setattr(plugin, "app_configured", lambda: True)
    monkeypatch.setattr(plugin, "get_live_client", lambda account: Client(None))

    async def empty(client, query, scope, limit):
        return []

    monkeypatch.setattr(td, "search", empty)
    result = asyncio.run(plugin.telegram_search({"query": "x", "scope": "public"}, None))
    assert "nothing" in result["text"] and "all of Telegram" in result["text"] and not result.get("is_error")
    assert asyncio.run(plugin.telegram_search({"query": "x", "scope": "everywhere"}, None))["is_error"]
