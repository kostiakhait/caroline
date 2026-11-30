"""What is reported from the mailbox is decided by a ledger of what was told, not by the unread flag."""

import asyncio
import time

import pytest

from app import mail_reports as mr
from app import notification_policy as np
from app.microagents import mail_importance as mi


def _judge(monkeypatch, important_subjects=()):
    seen = {}

    async def judged(rules, messages):
        seen["rules"] = rules
        return {n for n, m in enumerate(messages, 1) if m["subject"] in important_subjects}

    monkeypatch.setattr(mi, "important_numbers", judged)
    return seen


def _letters():
    return [{"uid": 1, "from": "a@x", "subject": "contract"}, {"uid": 2, "from": "shop@y", "subject": "sale"}]


def _annotate(ws):
    messages = _letters()
    asyncio.run(mr.annotate(ws, "me@z", "INBOX", messages))
    return {m["uid"]: m for m in messages}


def test_a_letter_not_yet_reported_is_reported_whether_read_or_not(tmp_path, monkeypatch):
    _judge(monkeypatch, {"contract"})
    by = _annotate(str(tmp_path))
    assert by[1]["reportCode"] == "new" and by[2]["reportCode"] == "new"
    assert by[1]["important"] and not by[2]["important"]


def test_an_ordinary_letter_is_reported_once_and_marked_read(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    marked = mr.record_reported(ws, "me@z", "INBOX", [{"uid": 1}, {"uid": 2}])
    assert [m["uid"] for m in marked] == [2]
    by = _annotate(ws)
    assert by[2]["reportCode"] == "done"


def test_an_important_letter_is_reminded_for_a_day_until_the_owner_reacts(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    mr.record_reported(ws, "me@z", "INBOX", [{"uid": 1}])
    assert _annotate(ws)[1]["reportCode"] == "done"                      # told a moment ago
    ledger = mr.load(ws)
    key = mr.key_of("me@z", "INBOX", {"uid": 1})
    ledger[key]["last_at"] = time.time() - 3 * 3600
    mr._save(ws, ledger)
    assert _annotate(ws)[1]["reportCode"] == "repeat"                    # 3 h later, no reaction
    ledger[key]["first_at"] = time.time() - 30 * 3600
    mr._save(ws, ledger)
    assert _annotate(ws)[1]["reportCode"] == "done"                      # the day is over
    ledger[key]["first_at"] = time.time() - 4 * 3600
    mr._save(ws, ledger)
    mr.record_feedback(ws, "me@z", "INBOX", [{"uid": 1}])
    assert _annotate(ws)[1]["reportCode"] == "done"


def test_an_important_letter_cannot_be_marked_read_before_feedback(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    assert mr.blocks_read_mark(ws, "me@z", "INBOX", 1) == ""              # not reported yet: nothing to protect
    mr.record_reported(ws, "me@z", "INBOX", [{"uid": 1}])
    assert "stays unread" in mr.blocks_read_mark(ws, "me@z", "INBOX", 1)
    assert mr.blocks_read_mark(ws, "me@z", "INBOX", 2) == ""
    mr.record_feedback(ws, "me@z", "INBOX", [{"uid": 1}])
    assert mr.blocks_read_mark(ws, "me@z", "INBOX", 1) == ""


def test_the_owners_own_rules_reach_the_judge_and_a_failed_judge_protects_the_letter(tmp_path, monkeypatch):
    from app import instruction_memory

    ws = str(tmp_path)
    instruction_memory.add_instruction(ws, "Letters from my accountant are always important")
    seen = _judge(monkeypatch)
    _annotate(ws)
    assert seen["rules"] == ["Letters from my accountant are always important"]

    async def cannot(rules, messages):
        return None

    monkeypatch.setattr(mi, "important_numbers", cannot)
    other = str(tmp_path / "other")
    assert all(m["important"] for m in _annotate(other).values())


def test_the_judge_prompt_carries_the_rules_and_checks_numbers():
    prompt = mi.prompt_importance({"rules": ["rule one"], "messages": [{"from": "a", "subject": "s", "preview": "p"}]}, None)
    assert "rule one" in prompt and "[1] from: a" in prompt
    assert mi.verify_importance({"messages": [{}]}, {"important": [1]}) is None
    assert mi.verify_importance({"messages": [{}]}, {"important": [2]})


def test_messenger_notes_can_be_judged_by_the_owners_rules(tmp_path, monkeypatch):
    ws = str(tmp_path)
    delivered = []
    verdicts = [{1}, set()]

    async def judged(rules, messages):
        return verdicts.pop(0)

    monkeypatch.setattr(mi, "important_numbers", judged)
    monkeypatch.setattr(np, "BATCH_WINDOW_S", 0.05)
    np.set_entry(ws, np.IMPORTANT, service="telegram", account="owner")
    note = '[New Telegram message in the owner\'s account, from "A":\nhello'

    async def go():
        np.route(ws, note, delivered.append, delivered.append, service="telegram")
        np.route(ws, note.replace("hello", "bye"), delivered.append, delivered.append, service="telegram")
        await asyncio.sleep(0.3)

    asyncio.run(go())
    assert len(delivered) == 1 and "hello" in delivered[0]      # the second one waits for the digest
