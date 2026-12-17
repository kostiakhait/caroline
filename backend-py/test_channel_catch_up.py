"""Slack and Discord read on reconnect what came while Caroline was not connected (2026-12-02)."""

import asyncio
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app import channel_seen


def _fresh_store(tmp_path, monkeypatch):
    store = channel_seen.SeenStore(tmp_path / "channel_seen.json")
    monkeypatch.setattr(channel_seen, "seen", store)
    return store


def test_slack_reads_direct_chats_and_mentions_since_it_was_last_connected(tmp_path, monkeypatch):
    from app import slack_channel

    store = _fresh_store(tmp_path, monkeypatch)
    now = time.time()

    class Web:
        async def conversations_list(self, **kwargs):
            return {"channels": [{"id": "D1", "is_im": True}, {"id": "C1", "is_member": True}, {"id": "C2", "is_member": False}]}

        async def conversations_history(self, channel, oldest, limit):
            assert float(oldest) < now - 3600
            data = {
                "D1": [{"ts": f"{now - 60:.6f}", "user": "U2", "text": "are you there?"},
                       {"ts": f"{now - 120:.6f}", "user": "ME", "text": "mine"}],
                "C1": [{"ts": f"{now - 30:.6f}", "user": "U3", "text": "<@ME> please look"},
                       {"ts": f"{now - 40:.6f}", "user": "U3", "text": "chatter"}],
            }
            return {"messages": data[channel]}

    told = []
    deliver = lambda account, event, missed=False: (told.append((event["channel"], event["text"], missed)),
                                                    store.note("slack:owner", event["channel"], event["ts"]))
    assert asyncio.run(slack_channel.catch_up_missed(Web(), "owner", "ME", deliver)) == 0      # first run: time only
    store._of("slack:owner")["aliveAt"] = now - 7200
    assert asyncio.run(slack_channel.catch_up_missed(Web(), "owner", "ME", deliver)) == 2
    assert sorted(told) == [("C1", "<@ME> please look", True), ("D1", "are you there?", True)]
    store._of("slack:owner")["aliveAt"] = now - 7200
    assert asyncio.run(slack_channel.catch_up_missed(Web(), "owner", "ME", deliver)) == 0      # nothing twice


def test_discord_reads_known_chats_and_server_channels(tmp_path, monkeypatch):
    stub = types.ModuleType("discord")
    stub.Message = object
    stub.DMChannel = type("DMChannel", (), {})
    stub.Client = object
    stub.Intents = SimpleNamespace(default=lambda: SimpleNamespace())
    monkeypatch.setitem(sys.modules, "discord", stub)
    sys.modules.pop("app.discord_channel", None)
    from app import discord_channel

    store = _fresh_store(tmp_path, monkeypatch)
    store.note("discord:self", 11, 100)
    now = datetime.now(timezone.utc)

    class Channel:
        def __init__(self, cid, messages):
            self.id, self.messages = cid, messages

        async def history(self, after, limit, oldest_first):
            for m in self.messages:
                if m.created_at > after:
                    yield m

    dm = Channel(11, [SimpleNamespace(id=99, created_at=now - timedelta(minutes=50)),
                      SimpleNamespace(id=101, created_at=now - timedelta(minutes=5))])
    text = Channel(22, [SimpleNamespace(id=200, created_at=now - timedelta(minutes=3))])
    client = SimpleNamespace(get_channel=lambda cid: dm if cid == 11 else None, private_channels=[],
                             guilds=[SimpleNamespace(text_channels=[text])])
    told = []

    async def handle(message, missed=False):
        chan = 11 if message.id < 200 else 22
        told.append(message.id)
        store.note("discord:self", chan, message.id)

    store._of("discord:self")["aliveAt"] = time.time() - 3600
    assert asyncio.run(discord_channel.catch_up_missed(client, handle)) == 2
    assert told == [101, 200]                                              # 99 was already handled
    sys.modules.pop("app.discord_channel", None)
