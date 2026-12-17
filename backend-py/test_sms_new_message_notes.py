"""A text received by the owner's phone becomes a note (2026-12-02); the first sync of a device brings history only."""

import asyncio

from app.plugins import companion_api as ca


def test_only_new_received_texts_after_the_first_sync_become_notes(monkeypatch):
    notes = []
    monkeypatch.setattr(ca, "_on_new_sms", notes.append)
    replies = iter([
        {"messages": [{"threadId": 1, "date": 1, "type": 1, "body": "old", "address": "+1555"}]},
        {"messages": [{"threadId": 1, "date": 2, "type": 1, "body": "new one", "address": "+1555"},
                      {"threadId": 1, "date": 3, "type": 2, "body": "sent by him", "address": "+1555"}]},
    ])

    async def noop(*a, **k):
        return None

    async def get_mine(path):
        return next(replies) if path.endswith("sync_response") else None

    monkeypatch.setattr(ca, "_safe_delete", noop)
    monkeypatch.setattr(ca, "set_mine", noop)
    monkeypatch.setattr(ca, "get_mine", get_mine)
    store = {"devices": {}}
    asyncio.run(ca._sms_sync_one_device(store, "dev", "+1999"))
    assert notes == []                                                   # the first sync: history only
    asyncio.run(ca._sms_sync_one_device(store, "dev", "+1999"))
    assert len(notes) == 1 and "new one" in notes[0] and "sent by him" not in notes[0]
