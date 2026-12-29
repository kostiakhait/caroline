"""Participants, invitations and answers (app/invitations.py), and custom recurrence. Run: python -m pytest test_calendar_invitations.py -q"""

import asyncio
import base64
from datetime import datetime, timedelta, timezone

import pytest

from app import calendar_watch as cw
from app import invitations as inv
from app import send_identity
from app import user_calendar as uc

TZ = datetime.now().astimezone().tzinfo
SOON = (datetime.now().astimezone() + timedelta(days=5)).replace(hour=15, minute=0, second=0, microsecond=0)
ME = "me@example.com"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(send_identity, "email_roles", lambda _ws: {ME: "owner", "her@example.com": "caroline"})
    sent = []

    async def fake_make_ics(args):
        sent.append(args)
        return {"file": {"data": base64.b64encode(b"BEGIN:VCALENDAR").decode()}, "uid": args["uid"]}

    monkeypatch.setattr(inv, "_make_ics", fake_make_ics)
    return str(tmp_path), sent


def _ics(method, uid, attendee_line, organizer=ME, sequence=0, start=SOON):
    stamp = lambda d: d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return (f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:t\r\nMETHOD:{method}\r\nBEGIN:VEVENT\r\nUID:{uid}\r\n"
            f"DTSTART:{stamp(start)}\r\nDTEND:{stamp(start + timedelta(hours=1))}\r\nSUMMARY:Planning\r\nSEQUENCE:{sequence}\r\n"
            f"ORGANIZER:mailto:{organizer}\r\n{attendee_line}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n").encode()


def test_participants_are_validated_and_keep_their_answers(ws):
    folder, _ = ws
    event, _created = uc.add(folder, {"title": "Planning", "start": SOON.isoformat(), "attendees": ["Anna <anna@x.org>", "bob@x.org"]})
    assert [p["email"] for p in event["attendees"]] == ["anna@x.org", "bob@x.org"] and event["attendees"][0]["name"] == "Anna"
    uc.mark(folder, event["id"], attendees=[{**event["attendees"][0], "status": "accepted"}, event["attendees"][1]])
    again = uc.update(folder, event["id"], {"attendees": [{"email": "anna@x.org"}, {"email": "kim@x.org"}]})
    assert [(p["email"], p["status"]) for p in again["attendees"]] == [("anna@x.org", "accepted"), ("kim@x.org", "needs-action")]
    with pytest.raises(ValueError):
        uc.update(folder, event["id"], {"attendees": ["not an address"]})


def test_invite_update_and_cancel_follow_what_the_people_were_told(ws):
    folder, made = ws
    event, _ = uc.add(folder, {"title": "Planning", "start": SOON.isoformat(), "attendees": ["anna@x.org"]})
    eid = event["id"]
    assert inv.pending(folder, event) == {"invite": ["anna@x.org"], "update": [], "removed": []}
    letter = asyncio.run(inv.draft(folder, eid, "request"))
    assert letter["address"] == ME and letter["to"] == ["anna@x.org"] and letter["subject"].startswith("Invitation: Planning")
    assert made[-1]["method"] == "REQUEST" and made[-1]["sequence"] == 0 and made[-1]["organizer"] == {"email": ME}
    assert uc.get(folder, eid).get("sent") is None                      # writing a letter sends nothing
    args = inv.send_args(letter)
    assert args["attachments"][0]["contentType"].startswith("text/calendar; method=REQUEST")
    inv.on_sent(folder, args["attachments"])
    event = uc.get(folder, eid)
    assert event["sent"]["emails"] == ["anna@x.org"] and not any(inv.pending(folder, event).values())

    event = uc.update(folder, eid, {"start": (SOON + timedelta(hours=1)).isoformat()})
    assert inv.pending(folder, event)["update"] == ["anna@x.org"]
    update = asyncio.run(inv.draft(folder, eid, "request", lang="ru"))
    assert update["sequence"] == 1 and update["subject"].startswith("Приглашение изменено")
    inv.on_sent(folder, inv.send_args(update)["attachments"])

    uc.update(folder, eid, {"attendees": []})
    assert inv.pending(folder, uc.get(folder, eid))["removed"] == ["anna@x.org"]
    cancel = asyncio.run(inv.draft(folder, eid, "cancel"))
    assert cancel["to"] == ["anna@x.org"] and made[-1]["method"] == "CANCEL" and cancel["sequence"] == 2
    inv.on_sent(folder, inv.send_args(cancel)["attachments"])
    assert uc.get(folder, eid)["sent"]["emails"] == []


def test_a_participants_answer_by_mail_is_noted(ws):
    folder, _ = ws
    event, _ = uc.add(folder, {"title": "Planning", "start": SOON.isoformat(), "attendees": ["anna@x.org"]})
    inv.on_sent(folder, inv.send_args(asyncio.run(inv.draft(folder, event["id"], "request")))["attachments"])
    uid = uc.get(folder, event["id"])["uid"]
    reply = _ics("REPLY", uid, "ATTENDEE;PARTSTAT=ACCEPTED:mailto:anna@x.org")
    assert inv.take_in(folder, reply, "", ME, "Mallory <mallory@x.org>") == ""      # not her letter: not her answer
    assert "answer" in inv.take_in(folder, reply, "", ME, "Anna <anna@x.org>")
    assert uc.get(folder, event["id"])["attendees"][0]["status"] == "accepted"


def test_an_invitation_to_the_owner_arrives_and_is_answered(ws):
    folder, made = ws
    raw = _ics("REQUEST", "inv-9", f"ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:{ME}", organizer="boss@x.org")
    message = {"from": "boss@x.org", "attachments": [{"index": 0, "filename": "invite.ics", "contentType": "text/calendar"},
                                                     {"index": 1, "filename": "a.pdf", "contentType": "application/pdf"}]}

    async def download(index):
        assert index == 0
        return raw

    assert asyncio.run(inv.read_letter(folder, "her@example.com", message, download)) == ""   # her box is not his
    assert "1 added" in asyncio.run(inv.read_letter(folder, ME, message, download))
    (event,) = uc.all_events(folder)
    assert event["myStatus"] == "needs-action" and event["mailbox"] == ME and inv.is_guest(folder, event)
    assert not any(inv.pending(folder, event).values())
    with pytest.raises(ValueError):
        asyncio.run(inv.draft(folder, event["id"], "request"))
    letter = asyncio.run(inv.draft(folder, event["id"], "reply", status="declined"))
    assert letter["to"] == ["boss@x.org"] and made[-1]["method"] == "REPLY"
    assert made[-1]["attendees"] == [{"email": ME, "status": "declined"}] and made[-1]["uid"] == "inv-9"
    inv.on_sent(folder, inv.send_args(letter)["attachments"])
    assert uc.get(folder, event["id"])["myStatus"] == "declined"
    assert "removed" in inv.take_in(folder, _ics("CANCEL", "inv-9", f"ATTENDEE:mailto:{ME}", organizer="boss@x.org"), "", ME)
    assert uc.all_events(folder) == []


def test_custom_rules_expand(ws):
    folder, _ = ws
    start = datetime(2027, 1, 4, 10, 0, tzinfo=TZ)                         # a Monday
    until = datetime(2027, 1, 22, 23, 59, 59, tzinfo=TZ).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    uc.add(folder, {"title": "Gym", "start": start.isoformat(), "rrule": f"FREQ=WEEKLY;BYDAY=MO,TH;UNTIL={until}"})
    uc.add(folder, {"title": "Board", "start": start.isoformat(), "rrule": "FREQ=MONTHLY;BYDAY=1MO;COUNT=3"})
    window = (datetime(2027, 1, 1, tzinfo=TZ), datetime(2027, 6, 1, tzinfo=TZ))
    assert [o["start"][8:10] for o in uc.expand(folder, *window, query="gym")] == ["04", "07", "11", "14", "18", "21"]
    assert [o["start"][:10] for o in uc.expand(folder, *window, query="board")] == ["2027-01-04", "2027-02-01", "2027-03-01"]


def test_the_dialogue_writes_letters_and_does_not_delete_behind_the_peoples_back(ws, monkeypatch):
    from app.plugins import owner_calendar_plugin as plugin

    folder, _ = ws
    monkeypatch.setattr(plugin, "WORKSPACE_DIR", folder)
    added = asyncio.run(plugin.owner_calendar_add({"title": "Planning", "start": SOON.isoformat(), "participants": ["anna@x.org"]}, None))
    assert "not invited yet: anna@x.org" in added["text"]
    eid = uc.all_events(folder)[0]["id"]
    drafted = asyncio.run(plugin.owner_calendar_invite({"id": eid}, None))
    assert "NOT sent" in drafted["text"] and "email_send" in drafted["text"]
    inv.on_sent(folder, inv.send_args(asyncio.run(inv.draft(folder, eid, "request")))["attachments"])
    assert asyncio.run(plugin.owner_calendar_delete({"id": eid}, None))["is_error"]
    assert "Deleted" in asyncio.run(plugin.owner_calendar_delete({"id": eid, "withoutTelling": True}, None))["text"]


def test_the_page_sends_only_the_letter_it_showed(ws, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import user_calendar_api as api

    folder, _ = ws
    monkeypatch.setattr(api, "WORKSPACE_DIR", folder)
    outbox = []

    async def fake_send(args):
        outbox.append(args)
        inv.on_sent(folder, args["attachments"])
        return {"text": "Sent"}

    monkeypatch.setattr(api, "_send", fake_send)
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    made = client.post("/api/user-calendar/events", json={"title": "Planning", "start": SOON.isoformat(), "attendees": [{"email": "anna@x.org"}]}).json()
    assert made["pending"]["invite"] == ["anna@x.org"] and made["mailboxes"] == [ME]
    letter = client.post(f"/api/user-calendar/events/{made['event']['id']}/letter", json={"kind": "request"}).json()["letter"]
    assert not outbox
    assert client.post("/api/user-calendar/send", json={"path": "C:/Windows/win.ini"}).status_code == 404
    assert client.post("/api/user-calendar/send", json={"path": letter["path"]}).json()["ok"]
    assert outbox[0]["to"] == ["anna@x.org"] and outbox[0]["subject"] == letter["subject"]
    assert client.get(f"/api/user-calendar/events/{made['event']['id']}").json()["told"] == ["anna@x.org"]


def test_the_letter_says_the_time_in_the_zone_it_names(ws):
    folder, _ = ws
    event, _ = uc.add(folder, {"title": "Call", "start": "2027-03-01T09:00:00+00:00", "attendees": ["anna@x.org"]})
    letter = asyncio.run(inv.draft(folder, event["id"], "request", tzid="Asia/Tokyo"))
    assert "2027-03-01 18:00 - 19:00 (Asia/Tokyo)" in letter["text"]
