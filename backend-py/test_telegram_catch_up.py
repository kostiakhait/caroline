"""Telegram messages that arrived while Caroline was not connected are read on reconnect (2026-12-02)."""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app import telegram_channel as tc


def _msg(chat, mid, minutes_ago, out=False):
    return SimpleNamespace(chat_id=chat, id=mid, out=out, date=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago))


class _Client:
    def __init__(self, chats):
        self.chats = chats   # chat id -> messages, oldest first

    async def iter_dialogs(self, limit):
        for chat, messages in self.chats.items():
            yield SimpleNamespace(id=chat, message=messages[-1] if messages else None)

    async def iter_messages(self, dialog, limit, min_id):
        for m in reversed(self.chats[dialog.id]):
            if m.id > min_id:
                yield m


def _run(client, store):
    handled = []

    async def handle(message, missed=False):
        assert missed
        store.note("self", message.chat_id, message.id)
        handled.append((message.chat_id, message.id))

    asyncio.run(tc._catch_up_missed(client, "self", handle))
    return handled


def test_the_first_run_only_records_and_later_runs_read_what_was_missed(tmp_path, monkeypatch):
    store = tc._SeenStore()
    monkeypatch.setattr(store, "_path", lambda: tmp_path / "telegram_seen.json")
    monkeypatch.setattr(tc, "_seen", store)
    client = _Client({1: [_msg(1, 10, 500)], 2: [_msg(2, 5, 400)]})
    assert _run(client, store) == []                                     # first run: nothing is "missed"
    assert store.last("self", 1) == 10 and store.alive_at("self")

    # offline for an hour: a known chat got two messages (one ours), a new person wrote
    store._account("self")["aliveAt"] = time.time() - 3600
    client.chats[1] += [_msg(1, 11, 30), _msg(1, 12, 20, out=True), _msg(1, 13, 10)]
    client.chats[3] = [_msg(3, 100, 2 * 24 * 60), _msg(3, 101, 15)]      # an old one from before the outage stays out
    assert sorted(_run(client, store)) == [(1, 11), (1, 13), (3, 101)]
    assert _run(client, store) == []                                     # nothing twice


def test_the_store_survives_a_restart(tmp_path, monkeypatch):
    path = tmp_path / "telegram_seen.json"
    first = tc._SeenStore()
    monkeypatch.setattr(first, "_path", lambda: path)
    first.note("owner", -100, 7)
    first.alive("owner", force=True)
    second = tc._SeenStore()
    monkeypatch.setattr(second, "_path", lambda: path)
    assert second.last("owner", -100) == 7 and second.alive_at("owner")
