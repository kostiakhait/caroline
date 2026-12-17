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


def test_an_important_letter_is_reported_and_junk_is_skipped_whether_read_or_not(tmp_path, monkeypatch):
    _judge(monkeypatch, {"contract"})
    by = _annotate(str(tmp_path))
    assert by[1]["reportCode"] == "new" and "waiting for the owner's reaction" in by[1]["report"]
    assert by[2]["reportCode"] == "skip" and "do NOT report" in by[2]["report"]
    assert by[1]["important"] and not by[2]["important"]


def test_a_skipped_letter_is_marked_read_and_never_mentioned(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    marked = mr.record_reported(ws, "me@z", "INBOX", [{"uid": 1}, {"uid": 2}])
    assert [m["uid"] for m in marked] == [2]
    assert _annotate(ws)[2]["reportCode"] == "done"


def _age(ws, uid, **ago_s):
    ledger = mr.load(ws)
    key = mr.key_of("me@z", "INBOX", {"uid": uid})
    for field, ago in ago_s.items():
        ledger[key][field] = time.time() - ago
    mr._save(ws, ledger)


def test_an_important_letter_is_in_every_report_until_the_owner_reacts(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    mr.record_reported(ws, "me@z", "INBOX", [{"uid": 1}])
    assert _annotate(ws)[1]["reportCode"] == "done"                      # the same report run
    _age(ws, 1, last_at=119 * 60)                                         # a two-hourly report that came early
    assert _annotate(ws)[1]["reportCode"] == "repeat"
    _age(ws, 1, first_at=10 * 24 * 3600, last_at=3 * 3600)               # days later, still no reaction
    by = _annotate(ws)
    assert by[1]["reportCode"] == "repeat" and "waiting for the owner's reaction" in by[1]["report"]
    mr.record_feedback(ws, "me@z", "INBOX", [{"uid": 1}])
    assert _annotate(ws)[1]["reportCode"] == "done"


def test_a_waiting_letter_outside_the_listed_window_comes_back(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    mr.record_reported(ws, "me@z", "INBOX", [{"uid": 1}, {"uid": 2}])
    _age(ws, 1, last_at=3 * 3600)
    waiting = mr.awaiting_reaction(ws, "me@z", "INBOX", {3, 4})
    assert [(w["uid"], w["subject"], w["reportCode"]) for w in waiting] == [(1, "contract", "repeat")]
    assert mr.awaiting_reaction(ws, "me@z", "INBOX", {1}) == []           # listed already
    mr.record_feedback(ws, "me@z", "INBOX", [{"uid": 1}])
    assert mr.awaiting_reaction(ws, "me@z", "INBOX", set()) == []


def test_letters_judged_by_the_old_definition_are_judged_again(tmp_path, monkeypatch):
    ws = str(tmp_path)
    mr._save(ws, {mr.key_of("me@z", "INBOX", {"uid": 1}): {"important": False, "reports": 1, "last_at": 1}})
    _judge(monkeypatch, {"contract"})
    by = _annotate(ws)
    assert by[1]["important"] and by[1]["reportCode"] == "repeat"


def test_an_important_letter_cannot_be_marked_read_before_feedback(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    assert "stays unread" in mr.blocks_read_mark(ws, "me@z", "INBOX", 1)  # not reported yet: protected too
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
    assert "visa centres" in mi.prompt_importance({"rules": [], "messages": []}, None)   # institutions count too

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


def test_a_listing_carries_the_waiting_letters_of_its_folder(tmp_path, monkeypatch):
    import json as _json

    from app.plugins import email_credentials, email_plugin as ep

    ws = str(tmp_path)
    _judge(monkeypatch, {"contract"})
    _annotate(ws)
    mr.record_reported(ws, "me@z", "INBOX", [{"uid": 1}, {"uid": 2}])
    ledger = mr.load(ws)
    ledger[mr.key_of("me@z", "INBOX", {"uid": 1})]["last_at"] = time.time() - 3 * 3600
    mr._save(ws, ledger)

    async def fill(args):
        return {"password": "p", "imapHost": "h", **args}

    async def with_session(fn):
        return [{"uid": 7, "from": "b@x", "subject": "news"}]

    monkeypatch.setattr(ep, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(email_credentials, "fill", fill)
    monkeypatch.setattr(email_credentials, "remember_after_success", lambda args: None)
    monkeypatch.setattr(ep._sessions, "with_session", with_session)
    listed = _json.loads(asyncio.run(ep.email_list_messages({"address": "me@z", "unseenOnly": True}, None))["text"])
    assert [(m["uid"], m.get("awaitingReaction", False)) for m in listed] == [(7, False), (1, True)]
    searched = _json.loads(asyncio.run(ep.email_list_messages({"address": "me@z", "query": "x"}, None))["text"])
    assert [m["uid"] for m in searched] == [7]
