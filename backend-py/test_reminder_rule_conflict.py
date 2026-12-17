"""A recurring reminder that contradicts a standing rule is put to the user, not rewritten."""

import asyncio

from app import reminder_rule_check as rc
from app.microagents import reminder_rule_conflict as agent

REMINDERS = [{"id": "r1", "note": "Check the mail. Report newsletters."}]


def test_verify_wants_an_exact_sentence_of_a_known_reminder():
    given = {"rules": ["no newsletters"], "reminders": REMINDERS}
    ok = {"reminder_id": "r1", "rule": "no newsletters", "sentence": "Report newsletters.", "replacement": ""}
    assert agent.verify_conflict(given, {"conflicts": [ok]}) is None
    assert agent.verify_conflict(given, {"conflicts": [{**ok, "sentence": "report the newsletters"}]})
    assert agent.verify_conflict(given, {"conflicts": [{**ok, "reminder_id": "r2"}]})


def test_conflict_gives_a_note_that_asks_first(monkeypatch):
    async def find(rules, reminders):
        return [{"reminder_id": "r1", "rule": rules[0], "sentence": "Report newsletters.", "replacement": ""}]

    monkeypatch.setattr(rc, "recurring_reminders", lambda: REMINDERS)
    monkeypatch.setattr(rc, "_find", find)
    note = asyncio.run(rc.check(["no newsletters"]))
    assert "only after they agree" in note and "r1" in note and "(delete it)" in note


def test_nothing_to_check(monkeypatch):
    monkeypatch.setattr(rc, "recurring_reminders", lambda: [])
    assert asyncio.run(rc.check(["rule"])) == ""
