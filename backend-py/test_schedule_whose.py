"""Her schedule and the owner's calendar are apart by code (owner's order 2026-12-27: «Нужно разделить расписания.
Жестко»): reminder.whose decides whose a reminder is; the owner's goes to his calendar and never stays in her schedule.
Run: python -m pytest test_schedule_whose.py -q"""

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app import user_calendar
from app.microagents import reminder_whose as rw
from app.plugins import scheduler_plugin as sp


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "WORKSPACE_DIR", str(tmp_path))
    return tmp_path


def whose(monkeypatch, answer):
    calls = []

    async def fake(note, schedule):
        calls.append(note)
        return answer(note) if callable(answer) else answer

    monkeypatch.setattr(sp, "_whose", fake)
    return calls


OWNER = {"whose": "owner", "title": "Pay Cloud.ru", "why": "his bill"}
HERS = {"whose": "caroline", "title": "", "why": "her work"}
LATER = (datetime.now().astimezone() + timedelta(days=2)).replace(microsecond=0).isoformat()
PAST = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat()


def schedule(ws):
    path = ws / "schedule.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def test_the_owners_reminder_goes_to_his_calendar_not_her_schedule(ws, monkeypatch):
    whose(monkeypatch, OWNER)
    result = run(sp.schedule_reminder({"due_at_iso": LATER, "note": "Напомнить Косте оплатить Cloud.ru"}, None))
    assert not result.get("is_error") and "calendar" in result["text"]
    assert schedule(ws) == []
    (event,) = user_calendar.all_events(str(ws))
    assert event["title"] == "Pay Cloud.ru" and event["alarms"] == [0] and event["description"].startswith("Напомнить")


def test_her_own_reminder_is_kept_and_marked_hers(ws, monkeypatch):
    whose(monkeypatch, HERS)
    run(sp.schedule_reminder({"due_at_iso": LATER, "note": "Continue the Play Console release"}, None))
    (record,) = schedule(ws)
    assert record["whose"] == "caroline"
    assert user_calendar.all_events(str(ws)) == []


def test_a_failed_check_leaves_it_unchecked_and_it_does_not_fire(ws, monkeypatch):
    whose(monkeypatch, None)
    run(sp.schedule_reminder({"due_at_iso": LATER, "note": "something"}, None))
    (record,) = schedule(ws)
    assert record["whose"] == "unchecked" and not sp.is_sorted(record)


def test_an_owners_repeating_reminder_keeps_its_rhythm_in_his_calendar(ws, monkeypatch):
    whose(monkeypatch, OWNER)
    run(sp.schedule_reminder({"cron": "0 0 9 14 3 *", "note": "Remind me of Anna's birthday"}, None))
    (event,) = user_calendar.all_events(str(ws))
    assert event["rrule"] == "FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=14"
    assert schedule(ws) == []


def test_an_owners_rhythm_the_calendar_cannot_hold_is_refused(ws, monkeypatch):
    whose(monkeypatch, OWNER)
    result = run(sp.schedule_reminder({"cron": "0 0 */2 * * *", "note": "Remind me to drink water"}, None))
    assert result.get("is_error") and "owner_calendar_add" in result["text"]
    assert schedule(ws) == [] and user_calendar.all_events(str(ws)) == []


def test_a_reminder_changed_into_the_owners_moves_to_his_calendar(ws, monkeypatch):
    whose(monkeypatch, HERS)
    run(sp.schedule_reminder({"due_at_iso": LATER, "note": "Check the release"}, None))
    rid = schedule(ws)[0]["id"]
    whose(monkeypatch, OWNER)
    result = run(sp.update_reminder({"id": rid, "note": "Remind Kostya to pay Cloud.ru"}, None))
    assert "calendar" in result["text"] and schedule(ws) == []
    assert len(user_calendar.all_events(str(ws))) == 1


def test_older_records_are_sorted_out(ws, monkeypatch):
    sp._save_reminders([
        {"id": "a", "dueAtIso": LATER, "note": "Пополните баланс Cloud.ru до 31 декабря", "fired": False, "cron": None},
        {"id": "b", "dueAtIso": LATER, "note": "Continue the release", "fired": False, "cron": None},
        {"id": "c", "dueAtIso": LATER, "note": "Remind me every two hours", "fired": False, "cron": "0 0 */2 * * *"},
        {"id": "d", "dueAtIso": LATER, "note": "already fired", "fired": True, "cron": None},
    ])
    whose(monkeypatch, lambda note: HERS if note.startswith("Continue") or note == "already fired" else OWNER)
    counts = run(sp.sort_out_schedule())
    assert counts == {"own": 1, "moved": 1, "owner_kept": 1, "unchecked": 0, "dismissed": 0, "events": 0}
    rows = {r["id"]: r for r in schedule(ws)}
    assert set(rows) == {"b", "c", "d"}
    assert rows["b"]["whose"] == "caroline" and rows["c"]["whose"] == "owner" and "whose" not in rows["d"]
    (event,) = user_calendar.all_events(str(ws))
    assert event["sourceRef"] == "a"


def test_an_unsorted_record_does_not_fire_until_it_is_sorted(ws, monkeypatch):
    sp._save_reminders([{"id": "x", "dueAtIso": PAST, "note": "Continue the release", "fired": False, "cron": None}])
    checked = asyncio.Event()

    async def slow(note, schedule):
        await checked.wait()
        return HERS

    monkeypatch.setattr(sp, "_whose", slow)
    fired = []

    async def go():
        task = sp.start_due_check_loop(lambda r: fired.append(r["id"]) or True, interval_s=0.02)
        await asyncio.sleep(0.1)
        before = list(fired)
        checked.set()
        await asyncio.sleep(0.1)
        task.cancel()
        return before

    before = run(go())
    assert before == [] and fired == ["x"]


def test_a_promise_to_come_back_is_hers_without_a_check(ws, monkeypatch):
    calls = whose(monkeypatch, OWNER)
    sp.keep_promise("2", "Come back to the upload", LATER, "")
    (record,) = schedule(ws)
    assert record["whose"] == "caroline" and calls == []


def test_cron_to_rrule():
    assert sp.cron_to_rrule("0 0 9 * * *") == "FREQ=DAILY"
    assert sp.cron_to_rrule("0 30 17 * * 6") == "FREQ=WEEKLY;BYDAY=SA"
    assert sp.cron_to_rrule("0 0 9 * * 1,3") == "FREQ=WEEKLY;BYDAY=MO,WE"
    assert sp.cron_to_rrule("0 0 9 1 * *") == "FREQ=MONTHLY;BYMONTHDAY=1"
    assert sp.cron_to_rrule("0 0 */2 * * *") is None
    assert sp.cron_to_rrule("0 0 9 1-5 * *") is None


def test_the_microagent_answer_is_checked():
    assert rw.verify_reminder_whose({}, {"whose": "owner", "title": "Pay", "why": ""}) is None
    assert rw.verify_reminder_whose({}, {"whose": "caroline", "why": ""}) is None
    assert rw.verify_reminder_whose({}, {"whose": "owner", "title": "", "why": ""})
    assert rw.verify_reminder_whose({}, {"whose": "both", "why": ""})
