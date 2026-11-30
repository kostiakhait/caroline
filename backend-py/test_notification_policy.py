"""Incoming-message notes are filtered and batched by code, from the user's rules."""

import asyncio

from app import notification_policy as np

NOTE = '[New Telegram DM in the owner\'s Telegram account, from "Ann Lee" (chat_id=5, message_id={n}, account="owner"):\nhi'
OWN = '[New WhatsApp message in your own WhatsApp account, from "Bob" (account="self"):\nhi'


def test_describe():
    assert np.describe(NOTE.format(n=1)) == ("telegram", "owner")
    assert np.describe(OWN) == ("whatsapp", "self")
    assert np.describe("[New Messenger message in the owner's Messenger account, from \"x\"")[0] == "messenger"


def test_the_most_specific_entry_wins_and_the_newest_replaces(tmp_path):
    ws = str(tmp_path)
    note = NOTE.format(n=1)
    assert np.mode_for(ws, note, "telegram", "owner") == np.REPORT
    np.set_entry(ws, np.SILENT, service="telegram", account="owner")
    np.set_entry(ws, np.REPORT, chat="Ann Lee", rule_id="r1")
    assert np.mode_for(ws, note, "telegram", "owner") == np.REPORT
    assert np.mode_for(ws, note.replace("Ann Lee", "Eve"), "telegram", "owner") == np.SILENT
    np.forget_rule(ws, "r1")
    assert np.mode_for(ws, note, "telegram", "owner") == np.SILENT
    np.set_entry(ws, np.DIGEST, service="telegram", account="owner")
    assert np.mode_for(ws, note, "telegram", "owner") == np.DIGEST and len(np.load(ws)["entries"]) == 1


def _route(ws, notes, monkeypatch):
    delivered, own = [], []
    monkeypatch.setattr(np, "BATCH_WINDOW_S", 0.01)
    monkeypatch.setattr(np, "_batcher", np.Batcher())

    async def scenario():
        for n in notes:
            np.route(ws, n, delivered.append, own.append)
        await asyncio.sleep(0.1)

    asyncio.run(scenario())
    return delivered, own


def test_notes_of_one_chat_make_one_turn(tmp_path, monkeypatch):
    delivered, _ = _route(str(tmp_path), [NOTE.format(n=1), NOTE.format(n=2)], monkeypatch)
    assert len(delivered) == 1 and "message_id=1" in delivered[0] and "message_id=2" in delivered[0]


def test_silent_never_reaches_the_model_but_other_notices_pass(tmp_path, monkeypatch):
    np.set_entry(str(tmp_path), np.SILENT, account="owner")
    delivered, _ = _route(str(tmp_path), [NOTE.format(n=1), "[The WhatsApp session expired.]"], monkeypatch)
    assert delivered == ["[The WhatsApp session expired.]"]


def test_her_own_account_is_still_answered_when_the_user_does_not_want_to_hear(tmp_path, monkeypatch):
    np.set_entry(str(tmp_path), np.SILENT)
    delivered, own = _route(str(tmp_path), [OWN], monkeypatch)
    assert not delivered and len(own) == 1 and "[[NO_UPDATE]]" in own[0]
