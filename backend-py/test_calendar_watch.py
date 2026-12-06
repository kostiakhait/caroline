"""The calendar watch (app/calendar_watch.py): reminders, the morning digest, added/moved/cancelled events."""

import asyncio
from datetime import datetime, timedelta

from app import calendar_watch as cw
from app.plugins import calendar_plugin

ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:test
BEGIN:VEVENT
UID:with-alarm
DTSTART:{start}
DTEND:{end}
SUMMARY:Visa centre
LOCATION:Peachtree St
BEGIN:VALARM
TRIGGER:-PT2H
ACTION:DISPLAY
END:VALARM
END:VEVENT
BEGIN:VEVENT
UID:plain
DTSTART:{start2}
DTEND:{end2}
SUMMARY:Call with Vincent
END:VEVENT
BEGIN:VEVENT
UID:allday
DTSTART;VALUE=DATE:{day}
DTEND;VALUE=DATE:{next_day}
SUMMARY:Holiday
END:VEVENT
END:VCALENDAR
"""

NOW = datetime(2026, 12, 3, 7, 0).astimezone()


def _utc(dt):
    return dt.astimezone(datetime.now().astimezone().tzinfo).astimezone(__import__("datetime").timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _events(now=NOW):
    text = ICS.format(start=_utc(now + timedelta(hours=3)), end=_utc(now + timedelta(hours=4)),
                      start2=_utc(now + timedelta(minutes=50)), end2=_utc(now + timedelta(minutes=80)),
                      day=now.strftime("%Y%m%d"), next_day=(now + timedelta(days=1)).strftime("%Y%m%d"))
    return cw.events_from_ics(text, "Main")


def test_ics_events_carry_their_own_alarms():
    by = {e["uid"]: e for e in _events()}
    assert by["with-alarm"]["alarms"] == [by["with-alarm"]["start"] - timedelta(hours=2)]
    assert by["plain"]["alarms"] == [] and by["allday"]["allDay"]


def test_reminders_come_at_the_events_alarms_or_an_hour_and_a_quarter_before():
    events = _events()
    fired = {}
    due = cw.due_reminders(events, fired, NOW)
    assert [(e["uid"], round((e["start"] - m).total_seconds() / 60)) for _k, e, m in due] == [("plain", 60)]
    later = NOW + timedelta(hours=1, minutes=1)
    due = cw.due_reminders(events, {k: 0 for k, _e, _m in due}, later)
    assert sorted((e["uid"], round((e["start"] - m).total_seconds() / 60)) for _k, e, m in due) == [("with-alarm", 120)]
    # the plain event's 15-minute reminder, missed while Caroline was off, still comes before it starts
    due = cw.due_reminders(events, {}, NOW + timedelta(minutes=45))
    assert ("plain", 15) in [(e["uid"], round((e["start"] - m).total_seconds() / 60)) for _k, e, m in due]
    assert cw.due_reminders(events, {}, NOW + timedelta(hours=5)) == []       # everything has started


def test_changes_since_the_last_reading():
    events = _events()
    before = {cw._key(e): cw._brief(e) for e in events}
    window_end = NOW + timedelta(days=30)
    assert cw.changes(before, events, NOW, window_end) == []
    moved = [dict(e, start=e["start"] + timedelta(hours=1)) if e["uid"] == "plain" else e for e in events if e["uid"] != "with-alarm"]
    added = moved + [dict(events[0], uid="new-one", summary="Dentist")]
    lines = cw.changes(before, added, NOW, window_end)
    assert any(l.startswith("CHANGED: Call with Vincent") for l in lines)
    assert any(l.startswith("NEW: Dentist") for l in lines)
    assert any(l.startswith("CANCELLED or removed: Visa centre") for l in lines)


def test_the_digest_lists_the_days_events_in_order():
    lines = cw.day_digest(_events(), NOW.date())
    assert lines[0] == "all day: Holiday" and lines[1].endswith("Call with Vincent") and "Visa centre" in lines[2]


def test_a_tick_tells_once_and_the_digest_comes_at_its_time(tmp_path, monkeypatch):
    ws = str(tmp_path)
    monkeypatch.setattr(calendar_plugin, "_load_local", lambda account: {"url": "u", "username": "n", "password": "p"} if account == "owner" else None)
    told = []
    read = lambda creds, start, end: _events()
    asyncio.run(cw.tick(ws, told.append, read=read, now=NOW + timedelta(minutes=11)))
    assert any("Calendar reminder" in n and "Call with Vincent" in n for n in told)
    assert not any("digest" in n for n in told)                              # 07:11 is before 08:00
    told.clear()
    asyncio.run(cw.tick(ws, told.append, read=read, now=NOW + timedelta(minutes=12)))
    assert told == []                                                          # nothing twice
    assert cw.set_digest_time(ws, "7:05") == "07:05"
    asyncio.run(cw.tick(ws, told.append, read=read, now=NOW + timedelta(minutes=13)))
    assert len(told) == 1 and "Morning calendar digest" in told[0] and "Holiday" in told[0]
