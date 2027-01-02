"""The owner's calendar (app/user_calendar.py, plugins/owner_calendar_plugin.py, app/user_calendar_api.py).
Run: python -m pytest test_user_calendar.py -q"""

import asyncio
from datetime import datetime, timedelta

import pytest

from app import calendar_watch as cw
from app import user_calendar as uc

TZ = datetime.now().astimezone().tzinfo
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=TZ)


def _at(hours=0, days=0, minutes=0):
    return (NOW + timedelta(hours=hours, days=days, minutes=minutes)).isoformat(timespec="seconds")


def test_an_event_is_stored_and_found_in_its_window(tmp_path):
    ws = str(tmp_path)
    event, created = uc.add(ws, {"title": "Dentist", "start": _at(hours=5), "location": "Main St"})
    assert created and event["end"] == _at(hours=6)                     # one hour when no end is given
    found = uc.expand(ws, NOW, NOW + timedelta(days=1))
    assert [o["title"] for o in found] == ["Dentist"] and found[0]["location"] == "Main St"
    assert uc.expand(ws, NOW + timedelta(days=2), NOW + timedelta(days=3)) == []
    assert [o["title"] for o in uc.expand(ws, NOW, NOW + timedelta(days=1), query="main")] == ["Dentist"]


def test_the_same_event_is_stored_once(tmp_path):
    ws = str(tmp_path)
    first, _ = uc.add(ws, {"title": "Call with Vincent", "start": _at(hours=3)})
    again, created = uc.add(ws, {"title": "call with Vincent!", "start": _at(hours=3, minutes=10)})
    assert not created and again["id"] == first["id"]
    _other, created = uc.add(ws, {"title": "Lunch", "start": _at(hours=3)})
    assert created and len(uc.all_events(ws)) == 2


def test_a_time_without_an_offset_is_read_in_the_named_zone(tmp_path):
    event, _ = uc.add(str(tmp_path), {"title": "Moscow call", "start": "2026-12-10T12:00:00", "tzid": "Europe/Moscow"})
    assert event["start"].endswith("+03:00")
    with pytest.raises(ValueError):
        uc.add(str(tmp_path), {"title": "x", "start": "2026-12-10T12:00:00", "tzid": "Mars/Base"})
    with pytest.raises(ValueError):
        uc.add(str(tmp_path), {"title": "x", "start": "not a time"})
    with pytest.raises(ValueError):
        uc.add(str(tmp_path), {"title": "ends first", "start": _at(hours=2), "end": _at(hours=1)})


def test_an_all_day_event_covers_its_days_and_a_recurring_one_expands(tmp_path):
    ws = str(tmp_path)
    uc.add(ws, {"title": "Conference", "start": "2026-12-10", "end": "2026-12-12", "allDay": True})
    days = uc.expand(ws, datetime(2026, 12, 11, tzinfo=TZ), datetime(2026, 12, 12, tzinfo=TZ))
    assert [o["title"] for o in days] == ["Conference"] and days[0]["end"] == "2026-12-12"
    event, _ = uc.add(ws, {"title": "Standup", "start": "2026-12-07T09:00:00", "rrule": "FREQ=WEEKLY;BYDAY=MO"})
    month = uc.expand(ws, datetime(2026, 12, 1, tzinfo=TZ), datetime(2027, 1, 1, tzinfo=TZ), query="standup")
    assert [o["start"][:10] for o in month] == ["2026-12-07", "2026-12-14", "2026-12-21", "2026-12-28"]
    uc.delete(ws, event["id"], occurrence=month[1]["occurrence"])        # one day of the series
    month = uc.expand(ws, datetime(2026, 12, 1, tzinfo=TZ), datetime(2027, 1, 1, tzinfo=TZ), query="standup")
    assert [o["start"][:10] for o in month] == ["2026-12-07", "2026-12-21", "2026-12-28"]
    assert uc.delete(ws, event["id"]) and uc.get(ws, event["id"]) is None


def test_update_keeps_the_length_when_the_start_moves(tmp_path):
    ws = str(tmp_path)
    event, _ = uc.add(ws, {"title": "Meeting", "start": _at(hours=2), "end": _at(hours=4)})
    moved = uc.update(ws, event["id"], {"start": _at(hours=5)})
    assert moved["start"] == _at(hours=5) and moved["end"] == _at(hours=7)
    assert uc.update(ws, "nope", {"title": "x"}) is None


def test_the_watch_reminds_of_the_owners_own_events(tmp_path):
    ws = str(tmp_path)
    uc.add(ws, {"title": "Call Anna", "start": _at(minutes=30), "alarms": [0]})      # a reminder at the very time
    uc.add(ws, {"title": "Silent thing", "start": _at(minutes=45), "alarms": []})
    uc.add(ws, {"title": "Doctor", "start": _at(minutes=50)})                          # the owner's default leads: 60 and 15
    told = []
    cw.set_digest_time(ws, "23:00")
    asyncio.run(cw.tick(ws, told.append, now=NOW + timedelta(minutes=1), sync=False))
    assert [n for n in told if "Doctor" in n] and not [n for n in told if "Call Anna" in n or "Silent" in n]
    told.clear()
    asyncio.run(cw.tick(ws, told.append, now=NOW + timedelta(minutes=30, seconds=20), sync=False))
    assert len(told) == 1 and "Call Anna" in told[0] and "now" in told[0]               # at its time, not before, once
    told.clear()
    asyncio.run(cw.tick(ws, told.append, now=NOW + timedelta(minutes=31), sync=False))
    assert told == []
    asyncio.run(cw.tick(ws, told.append, now=NOW + timedelta(minutes=36), sync=False))
    assert [n for n in told if "Doctor" in n] and not [n for n in told if "Silent" in n]   # the 15-minute lead


def test_the_owners_caldav_calendar_is_mirrored_and_her_own_is_not_read(tmp_path, monkeypatch):
    from app.plugins import calendar_plugin

    ws = str(tmp_path)
    asked = []
    monkeypatch.setattr(calendar_plugin, "_load_local",
                        lambda account: asked.append(account) or {"url": "u", "username": "n", "password": "p"})
    start = NOW + timedelta(hours=3)
    remote = [{"uid": "u1", "rid": "", "summary": "Visa centre", "location": "Peachtree St", "start": start,
               "end": start + timedelta(hours=1), "allDay": False, "alarms": [start - timedelta(hours=2)], "calendar": "Main"}]
    told = []
    asyncio.run(cw.tick(ws, told.append, read=lambda creds, a, b: remote, now=NOW))
    assert set(asked) == {"owner"}                                                       # her own account is never read out to him
    (event,) = uc.all_events(ws)
    assert event["source"] == "caldav:owner" and event["alarms"] == [120] and event["remote"]["uid"] == "u1"
    remote[0] = dict(remote[0], summary="Visa centre (moved)", start=start + timedelta(hours=1), end=start + timedelta(hours=2))
    asyncio.run(cw.tick(ws, told.append, read=lambda creds, a, b: remote, now=NOW + timedelta(minutes=5)))
    assert [e["title"] for e in uc.all_events(ws)] == ["Visa centre (moved)"] and any("CHANGED" in n for n in told)
    asyncio.run(cw.tick(ws, told.append, read=lambda creds, a, b: [], now=NOW + timedelta(minutes=10)))
    assert uc.all_events(ws) == [] and any("CANCELLED" in n for n in told)              # gone on the server, gone here


def test_an_invitation_goes_in_and_its_cancellation_takes_it_out(tmp_path):
    ws = str(tmp_path)
    # Ten days ahead of the real clock: import_invitation leaves a past meeting out (the date was fixed, 2026-12-15,
    # and the test failed once that day had gone).
    day = (datetime.now(TZ) + timedelta(days=10)).strftime("%Y%m%d")
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:t\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:inv-1\r\n"
           f"DTSTART:{day}T150000Z\r\nDTEND:{day}T160000Z\r\nSUMMARY:Board meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    events = cw.events_from_ics(ics)
    assert uc.import_invitation(ws, "REQUEST", events) == {"added": 1, "changed": 0, "removed": 0, "answers": 0}
    assert uc.import_invitation(ws, "REQUEST", events) == {"added": 0, "changed": 1, "removed": 0, "answers": 0}      # not twice
    assert len(uc.all_events(ws)) == 1 and uc.all_events(ws)[0]["source"] == "invitation"
    assert uc.import_invitation(ws, "PUBLISH", events) == {"added": 0, "changed": 0, "removed": 0, "answers": 0}      # an exported calendar is not an invitation
    assert uc.import_invitation(ws, "CANCEL", events) == {"added": 0, "changed": 0, "removed": 1, "answers": 0}
    assert uc.all_events(ws) == []


def test_the_dialogue_tools(tmp_path, monkeypatch):
    from app.plugins import owner_calendar_plugin as plugin

    monkeypatch.setattr(plugin, "WORKSPACE_DIR", str(tmp_path))
    added = asyncio.run(plugin.owner_calendar_add({"title": "Call mum", "start": _at(hours=4), "remindMinutes": [0]}, None))
    assert "Added" in added["text"] and not added.get("is_error")
    event_id = uc.all_events(str(tmp_path))[0]["id"]
    assert "Already" in asyncio.run(plugin.owner_calendar_add({"title": "Call mum", "start": _at(hours=4)}, None))["text"]
    listed = asyncio.run(plugin.owner_calendar_events({"start": _at(), "end": _at(days=1)}, None))
    assert "Call mum" in listed["text"] and event_id in listed["text"]
    changed = asyncio.run(plugin.owner_calendar_update({"id": event_id, "location": "home"}, None))
    assert "Changed" in changed["text"] and uc.get(str(tmp_path), event_id)["location"] == "home"
    assert asyncio.run(plugin.owner_calendar_update({"id": "nope", "title": "x"}, None))["is_error"]
    assert "Deleted" in asyncio.run(plugin.owner_calendar_delete({"id": event_id}, None))["text"]
    assert "Nothing" in asyncio.run(plugin.owner_calendar_events({"start": _at(), "end": _at(days=1)}, None))["text"]
    bad = asyncio.run(plugin.owner_calendar_add({"title": "x", "start": "soon"}, None))
    assert bad["is_error"]


def test_a_mirrored_event_is_changed_on_the_server_and_refused_when_the_server_refuses(tmp_path, monkeypatch):
    from app.plugins import calendar_plugin
    from app.plugins import owner_calendar_plugin as plugin

    ws = str(tmp_path)
    monkeypatch.setattr(plugin, "WORKSPACE_DIR", ws)
    event, _ = uc.add(ws, {"title": "Mirrored", "start": _at(hours=2), "remote": {"account": "owner", "uid": "srv-1", "rid": "", "calendar": "Main"}})
    sent = []

    async def refuse(args):
        sent.append(("delete", args))
        return {"text": "Deleting the event failed: 403", "is_error": True}

    monkeypatch.setattr(calendar_plugin, "caldav_delete_event", refuse)
    refused = asyncio.run(plugin.owner_calendar_delete({"id": event["id"]}, None))
    assert refused["is_error"] and uc.get(ws, event["id"]) is not None and sent[0][1]["uid"] == "srv-1"

    async def accept(args):
        sent.append(("delete", args))
        return {"text": "Deleted the event srv-1."}

    monkeypatch.setattr(calendar_plugin, "caldav_delete_event", accept)
    assert not asyncio.run(plugin.owner_calendar_delete({"id": event["id"]}, None)).get("is_error")
    assert uc.get(ws, event["id"]) is None


def test_the_page_and_its_api(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import user_calendar_api as api

    monkeypatch.setattr(api, "WORKSPACE_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    page = client.get("/calendar")
    assert page.status_code == 200 and "user-calendar/events" in page.text
    made = client.post("/api/user-calendar/events", json={"title": "From the page", "start": _at(hours=2)}).json()
    assert made["ok"] and made["event"]["source"] == "page"
    event_id = made["event"]["id"]
    got = client.get("/api/user-calendar/events", params={"start": _at(), "end": _at(days=1)}).json()
    assert [o["title"] for o in got["events"]] == ["From the page"]
    assert client.put(f"/api/user-calendar/events/{event_id}", json={"title": "Renamed"}).json()["event"]["title"] == "Renamed"
    assert client.post("/api/user-calendar/events", json={"title": "", "start": _at()}).status_code == 400
    assert client.delete(f"/api/user-calendar/events/{event_id}").json()["ok"]
    assert client.delete(f"/api/user-calendar/events/{event_id}").status_code == 404
    assert api.page_url("2026-12-10", "week").endswith("/calendar?date=2026-12-10&view=week")
    with pytest.raises(ValueError):
        api.page_url("tomorrow")


def test_a_digest_is_not_told_in_the_afternoon(tmp_path):
    ws = str(tmp_path)
    uc.add(ws, {"title": "Doctor", "start": _at(hours=5)})
    told = []
    asyncio.run(cw.tick(ws, told.append, now=NOW.replace(hour=14), sync=False))        # 08:00 is long past
    assert not any("digest" in n for n in told)
    asyncio.run(cw.tick(ws, told.append, now=NOW.replace(hour=14, minute=5), sync=False))
    assert not any("digest" in n for n in told)                                          # and it is not made up for later today


def test_adding_on_request_takes_over_what_was_read_in_the_background(tmp_path):
    ws = str(tmp_path)
    auto, _ = uc.add(ws, {"auto": True, "title": "Отвести Мишу к психологу завтра в 13:00", "start": _at(days=1)})
    event, created = uc.add(ws, {"title": "Миша к психологу", "start": auto["start"]})
    assert not created and event["id"] == auto["id"] and event["title"] == "Миша к психологу"
    assert len(uc.all_events(ws)) == 1


def test_the_calendar_tools_are_directly_callable():
    from app.plugins import owner_calendar_plugin
    assert owner_calendar_plugin.PLUGIN.always_loaded
