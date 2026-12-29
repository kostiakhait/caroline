"""What she cares about for the owner, and how sure she is of it (owner's orders 2026-12-27, app/matters.py): a matter
with no grounds is asked about once and dropped on his plain no; a date he has not confirmed is tentative and asked
about once a day, every two hours when it is less than three days away.
Run: python -m pytest test_matters.py -q"""

import asyncio
from datetime import datetime, timedelta

import pytest

from app import calendar_watch, instruction_capture, instruction_memory, matters, user_calendar
from app.plugins import scheduler_plugin as sp

NOW = datetime(2027, 1, 10, 12, 0).astimezone()


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "WORKSPACE_DIR", str(tmp_path))
    return str(tmp_path)


def judged_as(monkeypatch, **answer):
    out = {"grounds": True, "date_kind": "matter", "date_by_owner": False, "dismissed": False, "why": "t", **answer}

    async def fake(workspace_dir, note, when, source, tab_id, written_at=None):
        return out

    monkeypatch.setattr(matters, "check", fake)


# --- the cadence -------------------------------------------------------------------------------------------------------

def record(**fields):
    return {"importance": "grounded", "dateKind": "matter", "dateConfirmed": False, **fields}


def test_an_unconfirmed_date_far_ahead_is_asked_about_once_a_day():
    far = (NOW + timedelta(days=10)).isoformat()
    assert matters.to_ask(record(), far, NOW)["date"]
    asked = (NOW - timedelta(hours=23)).timestamp()
    assert not matters.to_ask(record(dateAskedAt=asked), far, NOW)["date"]
    assert matters.to_ask(record(dateAskedAt=(NOW - timedelta(hours=24)).timestamp()), far, NOW)["date"]


def test_a_near_date_is_asked_about_every_two_hours_at_most():
    near = (NOW + timedelta(days=2)).isoformat()
    assert not matters.to_ask(record(dateAskedAt=(NOW - timedelta(minutes=119)).timestamp()), near, NOW)["date"]
    assert matters.to_ask(record(dateAskedAt=(NOW - timedelta(hours=2)).timestamp()), near, NOW)["date"]


def test_confirmed_past_and_wakeup_dates_are_not_asked_about():
    ahead = (NOW + timedelta(days=5)).isoformat()
    assert not matters.to_ask(record(dateConfirmed=True), ahead, NOW)["date"]
    assert not matters.to_ask(record(dateKind="wakeup"), ahead, NOW)["date"]
    assert not matters.to_ask(record(), (NOW - timedelta(days=1)).isoformat(), NOW)["date"]


def test_whether_it_matters_is_asked_once():
    ahead = (NOW + timedelta(days=5)).isoformat()
    assert matters.to_ask(record(importance="unasked"), ahead, NOW)["importance"]
    assert not matters.to_ask(record(importance="asked"), ahead, NOW)["importance"]
    assert not matters.to_ask(record(importance="grounded"), ahead, NOW)["importance"]


def test_what_the_check_says_becomes_the_bookkeeping():
    assert matters.fields_of({"grounds": False, "date_kind": "matter", "date_by_owner": False}, "a letter") == {
        "importance": "unasked", "dateKind": "matter", "dateConfirmed": False, "dateSource": "a letter"}
    assert matters.fields_of({"grounds": True, "date_kind": "matter", "date_by_owner": True}, "x")["dateConfirmed"]
    assert matters.fields_of({"grounds": True, "date_kind": "wakeup", "date_by_owner": False}, "x")["dateConfirmed"]
    assert matters.fields_of(None, "x") == {"importance": "unchecked"}


# --- the questions and his answers -------------------------------------------------------------------------------------

def test_the_questions_go_out_in_one_note_and_are_marked_asked(ws, monkeypatch):
    ahead = (datetime.now().astimezone() + timedelta(days=10)).replace(microsecond=0).isoformat()
    sp._save_reminders([{"id": "r1", "note": "Check the grant call", "dueAtIso": ahead, "fired": False, "whose": "caroline",
                         **record(importance="unasked")}])
    user_calendar.add(ws, {"title": "Pay the marina", "start": ahead, "importance": "grounded", "dateKind": "matter",
                           "dateConfirmed": False, "dateSource": "a letter"})
    now = datetime.now().astimezone()
    items = matters.open_items(ws, now)
    assert sorted(i["ref"].split(":")[0] for i in items) == ["event", "reminder"]
    note = matters.questions_note(items)
    assert "ONE short message" in note and "Check the grant call" in note and "a letter" in note
    matters.mark_asked(ws, items, now)
    assert matters.open_items(ws, now) == []
    assert sp._load_reminders()[0]["importance"] == "asked"


def test_a_plain_no_drops_a_reminder_for_good_and_it_is_not_taken_up_again(ws, monkeypatch):
    sp._save_reminders([{"id": "r1", "note": "Check the newsletter", "dueAtIso": NOW.isoformat(), "fired": False}])
    assert "Dropped" in matters.answer(ws, "reminder:r1", False, None, None)
    assert sp._load_reminders() == [] and matters.dismissed(ws) == ["Check the newsletter"]
    judged_as(monkeypatch, dismissed=True)
    result = run(sp.schedule_reminder({"due_at_iso": NOW.isoformat(), "note": "Check that newsletter again"}, None))
    assert "does not matter" in result["text"] and sp._load_reminders() == []


def test_a_plain_no_drops_an_event_and_a_new_date_confirms_it(ws):
    event, _ = user_calendar.add(ws, {"title": "Webinar", "start": "2027-02-01T10:00:00+01:00"})
    other, _ = user_calendar.add(ws, {"title": "Hearing", "start": "2027-02-02T10:00:00+01:00", "dateConfirmed": False})
    matters.answer(ws, f"event:{event['id']}", False, None, None)
    assert user_calendar.get(ws, event["id"]) is None
    matters.answer(ws, f"event:{other['id']}", True, None, "2027-02-03T09:00:00+01:00")
    kept = user_calendar.get(ws, other["id"])
    assert kept["start"].startswith("2027-02-03T09:00") and kept["dateConfirmed"] is True and kept["importance"] == "yes"


def test_the_main_tab_asks_when_the_turn_is_delivered(ws, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "WORKSPACE_DIR", ws)
    ahead = (datetime.now().astimezone() + timedelta(days=10)).replace(microsecond=0).isoformat()
    user_calendar.add(ws, {"title": "Pay the marina", "start": ahead, "importance": "unasked", "dateKind": "matter",
                           "dateConfirmed": True})
    sent = []
    monkeypatch.setattr(main, "_on_reminder_due", lambda r: sent.append(r) or True)
    main._ask_about_matters()
    main._ask_about_matters()
    assert len(sent) == 1 and sent[0]["priority"] == "background" and "Pay the marina" in sent[0]["note"]


# --- what is kept is judged --------------------------------------------------------------------------------------------

def test_a_reminder_is_kept_with_its_bookkeeping(ws, monkeypatch):
    judged_as(monkeypatch, grounds=False)
    ahead = (datetime.now().astimezone() + timedelta(days=3)).replace(microsecond=0).isoformat()
    run(sp.schedule_reminder({"due_at_iso": ahead, "note": "Look at the offer", "time_from": "a letter from the bank"}, None))
    (r,) = sp._load_reminders()
    assert r["importance"] == "unasked" and r["dateConfirmed"] is False and r["dateSource"] == "a letter from the bank"


def test_a_note_that_cannot_be_understood_is_not_scheduled(ws, monkeypatch):
    async def unclear(note):
        return note, "which letters"

    monkeypatch.setattr(sp, "_formulate_note", unclear)
    result = run(sp.schedule_reminder({"due_at_iso": NOW.isoformat(), "note": "throw these away"}, None))
    assert result.get("is_error") and "which letters" in result["text"] and sp._load_reminders() == []


def test_the_calendar_is_judged_his_own_events_are_his(ws, monkeypatch):
    ahead = (datetime.now().astimezone() + timedelta(days=4)).replace(microsecond=0).isoformat()
    mine, _ = user_calendar.add(ws, {"title": "Dentist", "start": ahead, "source": "page"})
    letter, _ = user_calendar.add(ws, {"title": "Webinar offer", "start": ahead, "source": "letter"})
    spam, _ = user_calendar.add(ws, {"title": "Newsletter day", "start": ahead, "source": "letter"})
    old, _ = user_calendar.add(ws, {"title": "Past thing", "start": "2026-01-01T10:00:00+01:00", "source": "letter"})

    async def fake(workspace_dir, note, when, source, tab_id, written_at=None):
        return {"grounds": False, "date_kind": "matter", "date_by_owner": False, "dismissed": note.startswith("Newsletter"),
                "why": "t"}

    monkeypatch.setattr(matters, "check", fake)
    counts = run(sp.sort_out_schedule())
    assert counts["events"] == 2 and counts["dismissed"] == 1
    assert user_calendar.get(ws, mine["id"])["dateConfirmed"] is True
    assert user_calendar.get(ws, letter["id"])["importance"] == "unasked"
    assert user_calendar.get(ws, spam["id"]) is None and "importance" not in user_calendar.get(ws, old["id"])


def test_a_calendar_reminder_says_its_date_is_only_expected():
    start = NOW + timedelta(minutes=30)
    events = [{"uid": "u", "rid": "", "summary": "Pay", "location": "", "start": start, "end": start + timedelta(hours=1),
               "allDay": False, "alarms": [NOW - timedelta(minutes=1)], "noReminder": False, "tentative": True}]
    assert calendar_watch.due_reminders(events, {}, NOW)
    assert calendar_watch.day_digest(events, NOW.date())[0].startswith("(date not confirmed)")


# --- rules -------------------------------------------------------------------------------------------------------------

def test_a_rule_merged_with_a_kept_one_replaces_its_wording(tmp_path):
    ws = str(tmp_path)
    first, _, _ = instruction_memory.add_instruction(ws, "Не докладывать письма от Anthropic", 4)
    item, _, repeated = instruction_memory.add_instruction(
        ws, "Do not report letters from Anthropic or Yandex.", 5, same_as=first.id, merged=True)
    assert repeated and item.id == first.id and item.text == "Do not report letters from Anthropic or Yandex."
    assert len(instruction_memory.load_instructions(ws)) == 1


def test_an_unclear_rule_is_not_kept(monkeypatch):
    async def unclear(text, context, stored):
        return {"unclear": "which 450 letters"}

    async def merged(text, context, stored):
        return {"text": "Do not retell the owner's Telegram.", "same_as": "abc", "merged": True}

    monkeypatch.setattr(instruction_capture, "formulate", unclear)
    assert run(instruction_capture._formulated([{"text": "эти 450 писем выбрасывай", "applies": "future"}], "", [])) == []
    monkeypatch.setattr(instruction_capture, "formulate", merged)
    (rule,) = run(instruction_capture._formulated([{"text": "не пересказывай телеграм", "applies": "future"}], "", []))
    assert rule["text"] == "Do not retell the owner's Telegram." and rule["merged"] and rule["same_as"] == "abc"


def test_a_moment_written_with_z_is_read():
    # createdAtIso and calendar createdAt are written "...Z"; the dialogue window is anchored on it
    from app import matters
    moment = matters._moment("2026-12-20T02:05:44Z")
    assert moment is not None and moment.utcoffset().total_seconds() == 0
    assert (moment.year, moment.month, moment.day, moment.hour) == (2026, 12, 20, 2)
