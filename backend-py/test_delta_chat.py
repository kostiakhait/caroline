"""Delta Chat in Caroline: she reads the owner's chats only with his leave, and takes instructions only from his
addresses. Run: python -m pytest test_delta_chat.py -q"""

import asyncio
import json

from app import delta_channel, delta_chat
from app.plugins import delta_plugin


def _service(monkeypatch, tmp_path, sender):
    sent = []

    async def ask(account, path, body=None):
        if path == "status":
            return {"address": "me@relay" if account == "owner" else "caroline@relay"}
        if path == "chats":
            return {"chats": [{"kind": "ChatListItem", "id": 7, "name": "Ann", "summaryText2": "secret"}]}
        if path == "messages":
            return {"messages": [{"id": 1, "fromId": 2, "text": "do this", "sender": {"address": sender, "displayName": "x"}}]}
        sent.append((account, path, body))
        return {}

    monkeypatch.setattr(delta_chat, "ask", ask)
    monkeypatch.setattr(delta_chat, "WORKSPACE_DIR", str(tmp_path))
    return sent


def test_the_owners_chats_need_his_leave_and_hers_do_not(monkeypatch, tmp_path):
    _service(monkeypatch, tmp_path, "a@relay")

    async def go():
        assert "secret" not in (await delta_plugin.delta_list_chats({"account": "owner"}, None))["text"]
        assert "secret" in (await delta_plugin.delta_list_chats({}, None))["text"]
        assert (await delta_plugin.delta_get_messages({"account": "owner", "chat": 7}, None))["is_error"]
        delta_chat.set_readable(7, True)
        got = await delta_plugin.delta_get_messages({"account": "owner", "chat": 7}, None)
        assert json.loads(got["text"])[0]["text"] == "do this"

    asyncio.run(go())


def _handle(account, event):
    said, news = [], []

    async def go():
        await delta_channel.handle(account, event, lambda t, c: said.append((t, c)), news.append, lambda: True)

    asyncio.run(go())
    return said, news


def test_only_the_owners_addresses_instruct_her(monkeypatch, tmp_path):
    event = {"chatId": 7, "msgId": 1}
    _service(monkeypatch, tmp_path, "stranger@relay")
    said, news = _handle("self", event)
    assert not said and "not the owner" in news[0]
    _service(monkeypatch, tmp_path, "me@relay")
    said, news = _handle("self", event)
    assert said[0][1] == [7] and not news
    _service(monkeypatch, tmp_path, "phone@relay")
    delta_chat.add_owner_address("Phone@relay")
    assert _handle("self", event)[0]
    # his chats reach her only when allowed, and never as an instruction
    assert _handle("owner", event) == ([], [])
    delta_chat.set_readable(7, True)
    said, news = _handle("owner", event)
    assert not said and "information" in news[0]


def test_ask_shares_one_client(monkeypatch):
    """A new client per call built an SSL context every time and blocked the event loop for seconds."""
    import asyncio

    made = []

    class FakeResponse:
        status_code = 200

        def json(self):
            return {}

    class FakeClient:
        is_closed = False

        def __init__(self, **kwargs):
            made.append(kwargs)

        async def get(self, url, headers=None):
            return FakeResponse()

    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL", "127.0.0.1:1")
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL_TOKEN", "t")
    monkeypatch.setattr(delta_chat.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(delta_chat, "_client", None)

    async def go():
        for _ in range(3):
            await delta_chat.ask("self", "events")

    asyncio.run(go())
    assert len(made) == 1
