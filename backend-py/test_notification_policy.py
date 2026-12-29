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


def _route(ws, notes, monkeypatch, important=()):
    from app.microagents import mail_importance as mi

    delivered, own = [], []
    monkeypatch.setattr(np, "BATCH_WINDOW_S", 0.01)
    monkeypatch.setattr(np, "_batcher", np.Batcher())

    async def judged(rules, messages, recent=None):
        return {1} if any(word in messages[0]["preview"] for word in important) else set()

    monkeypatch.setattr(mi, "important_numbers", judged)

    async def scenario():
        for n in notes:
            np.route(ws, n, delivered.append, own.append)
        await asyncio.sleep(0.1)

    asyncio.run(scenario())
    return delivered, own


def test_notes_of_one_chat_make_one_turn(tmp_path, monkeypatch):
    np.set_entry(str(tmp_path), np.REPORT, account="owner")
    delivered, _ = _route(str(tmp_path), [NOTE.format(n=1), NOTE.format(n=2)], monkeypatch)
    assert len(delivered) == 1 and "message_id=1" in delivered[0] and "message_id=2" in delivered[0]


def test_the_owners_accounts_are_told_only_when_he_asked(tmp_path, monkeypatch):
    from app import action_ledger

    ws = str(tmp_path)
    delivered, own = _route(ws, [NOTE.format(n=1)], monkeypatch)
    assert delivered == [] and own == []                                   # nothing asked: never reaches the model
    # the answer in a conversation she held in his name at his request
    action_ledger.append(ws, "1", "telegram_send_message", {"chat": "Ann Lee", "text": "hello", "account": "owner"})
    delivered, _ = _route(ws, [NOTE.format(n=2)], monkeypatch)
    assert len(delivered) == 1
    # her own sends to the same person do not make his account's traffic hers to tell
    other = str(tmp_path / "other")
    action_ledger.append(other, "1", "telegram_send_message", {"chat": "Ann Lee", "text": "hello"})
    assert _route(other, [NOTE.format(n=3)], monkeypatch) == ([], [])


def test_silent_never_reaches_the_model_but_other_notices_pass(tmp_path, monkeypatch):
    np.set_entry(str(tmp_path), np.SILENT, account="owner")
    delivered, _ = _route(str(tmp_path), [NOTE.format(n=1), "[The WhatsApp session expired.]"], monkeypatch)
    assert delivered == ["[The WhatsApp session expired.]"]


def test_her_own_account_is_always_told_at_once(tmp_path, monkeypatch):
    np.set_entry(str(tmp_path), np.SILENT)
    delivered, own = _route(str(tmp_path), [OWN], monkeypatch)
    assert not delivered and len(own) == 1 and "[[NO_UPDATE]]" not in own[0] and "Message id m-" in own[0]


def test_an_important_message_waits_for_the_owners_reaction_in_every_report(tmp_path, monkeypatch):
    from app import message_reports as mr

    ws = str(tmp_path)
    urgent = OWN.replace("\nhi", "\nthe deadline is tomorrow")
    _, own = _route(ws, [urgent, OWN], monkeypatch, important=("deadline",))
    stamped = next(n for n in own if "deadline" in n)
    assert "considers this message IMPORTANT" in stamped and "waiting for the owner's reaction" in stamped
    assert "IMPORTANT" not in next(n for n in own if "deadline" not in n)
    waiting = mr.awaiting(ws)
    assert [w["text"] for w in waiting] == ["the deadline is tomorrow"]
    block = mr.report_block(ws)
    assert waiting[0]["id"] in block and "in every report" in block and "waiting for the owner's reaction" in block
    assert mr.report_block(ws) == block                                    # the next report again
    assert mr.record_feedback(ws, [waiting[0]["id"], "m-unknown"]) == [waiting[0]["id"]]
    assert mr.awaiting(ws) == [] and mr.report_block(ws) == ""


def test_a_text_to_the_owners_phone_is_told_only_in_a_conversation_she_held_for_him(tmp_path, monkeypatch):
    from app import action_ledger
    from app.plugins.companion_api import sms_note

    ws = str(tmp_path)
    note = sms_note("dev1", "+1 555 000 1111", {"address": "+1 (555) 010-2030", "body": "Yes, 5 pm works", "type": 1,
                                                 "threadId": 7, "date": 1796000000000})
    assert np.describe(note) == ("sms", "owner")
    assert _route(ws, [note], monkeypatch) == ([], [])                  # nobody asked
    action_ledger.append(ws, "1", "companion_sms_send", {"to": "15550102030", "text": "Is 5 pm ok?"})
    delivered, _ = _route(ws, [note], monkeypatch)
    assert len(delivered) == 1 and "Yes, 5 pm works" in delivered[0]
