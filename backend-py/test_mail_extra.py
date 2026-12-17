"""Rules, spam, snooze, import, export, invitations and the rest (app/mail_extra.py)."""
import asyncio
import base64
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import mail_api, mail_extra
from app.plugins import email_credentials, email_plugin

LETTER = json.dumps(["a@x.org", "INBOX", "5"])
ICS = (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:u1@x\r\nSUMMARY:Lunch\r\n"
       b"DTSTART:20261220T120000Z\r\nDTEND:20261220T130000Z\r\nORGANIZER:mailto:anna@x.org\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


@pytest.fixture
def page(monkeypatch, tmp_path):
    made = []

    async def call_v2(command, **params):
        made.append((command, params))
        if command == "email:getMessage":
            return {"from": "Anna <anna@x.org>", "subject": "Lunch", "text": "hello",
                    "attachments": [{"index": 0, "filename": "i.ics", "contentType": "text/calendar"}]}
        if command == "email:downloadAttachment":
            return {"filename": "i.ics", "content": base64.b64encode(ICS).decode()}
        if command == "email:getRaw":
            return {"content": base64.b64encode(b"From: a@x\r\nSubject: s\r\n\r\nbody\r\n").decode()}
        if command == "email:listMessages":
            return {"messages": [{"uid": "2"}, {"uid": "1"}], "nextBeforeUid": None}
        if command == "email:listFolders":
            return {"folders": ["INBOX", "Junk"], "inbox": "INBOX", "spam": "Junk"}
        return {}

    async def with_session(work):
        return await work("s")

    async def fill(args):
        return {"password": "p", "imapHost": "h", **args}

    monkeypatch.setattr(email_plugin, "call_v2", call_v2)
    monkeypatch.setattr(email_plugin._sessions, "with_session", with_session)
    monkeypatch.setattr(email_credentials, "fill", fill)
    monkeypatch.setattr(email_credentials, "remember_after_success", lambda args: None)
    monkeypatch.setattr(mail_extra, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(mail_extra, "_downloads", lambda: tmp_path)
    mail_api._state.update(at=time.monotonic(), version=0, accounts=["a@x.org"], problems={}, names={},
                           counts={"a@x.org": {"inbox": "INBOX", "spam": "Junk", "folders": ["INBOX", "Junk", "Work"]}})
    app = FastAPI()
    app.include_router(mail_api.router)
    with TestClient(app) as client:
        yield client, made, tmp_path


def test_rules(page):
    client, made, _ = page
    client.post("/api/mail/rules", json={"rules": [
        {"from": "news@", "action": "move", "folder": "Work"}, {"subject": "invoice", "action": "flag"},
        {"from": "quiet@", "action": "mute"}, {"action": "move"}, {"from": "x", "action": "bad"}]})
    assert len(client.get("/api/mail/rules").json()["rules"]) == 3
    letters = [{"uid": "1", "from": "News <news@y.org>", "subject": "a"}, {"uid": "2", "from": "b@y.org", "subject": "Your Invoice"},
               {"uid": "3", "from": "quiet@y.org", "subject": "c"}, {"uid": "4", "from": "d@y.org", "subject": "plain"}]
    kept = asyncio.run(mail_extra.sort_new("a@x.org", "INBOX", letters, mail_api._state["counts"]["a@x.org"]))
    assert [m["uid"] for m in kept] == ["2", "4"]
    assert [(c, p.get("destFolder") or p.get("flag")) for c, p in made] == [("email:moveMessage", "Work"), ("email:markFlag", "\\Flagged")]


def test_spam_learns(page):
    client, _, _ = page
    spammy = {"from": "deals@spam.biz", "subject": "cheap pills discount offer", "preview": "buy now cheap discount pills"}
    fine = {"from": "boss@work.org", "subject": "project meeting schedule", "preview": "agenda for the project meeting"}
    assert not mail_extra.is_spam(spammy)
    for _ in range(6):
        mail_extra.learn(spammy, True)
        mail_extra.learn(fine, False)
    assert mail_extra.is_spam({"from": "new@other.biz", "subject": "cheap discount pills offer", "preview": "buy cheap pills now"})
    assert not mail_extra.is_spam({"from": "x@y.org", "subject": "project meeting", "preview": "schedule agenda"})
    assert mail_extra.is_spam({"from": "Deals <deals@spam.biz>", "subject": "hello"})          # a marked sender
    assert client.post("/api/mail/spam", json={"letter": LETTER, "spam": True}).json() == {"ok": True}


def test_remind_later_is_a_calendar_reminder(page):
    from app import user_calendar

    client, _, folder = page
    until = time.time() + 3600
    assert client.post("/api/mail/snooze", json={"letter": LETTER, "until": until, "from": "Anna", "subject": "Lunch"}).json() == {"ok": True}
    events = user_calendar.all_events(str(folder))
    assert len(events) == 1 and events[0]["alarms"] == [0] and "uid 5" in events[0]["description"]
    assert events[0]["title"] == "Letter: Anna - Lunch"


def test_import_export(page):
    client, made, folder = page
    mbox = b"From a@x Mon Dec 14 10:00:00 2026\nSubject: one\n\nfirst\n\nFrom b@x Mon Dec 14 11:00:00 2026\nSubject: two\n\nsecond\n"
    assert len(mail_extra.split_letters(mbox)) == 2 and len(mail_extra.split_letters(b"Subject: x\r\n\r\nbody")) == 1

    def wait(job):
        for _ in range(100):
            state = client.post("/api/mail/job", json={"job": job}).json()
            if state["finished"]:
                return state
            time.sleep(0.05)

    done = wait(client.post("/api/mail/import", json={"account": "a@x.org", "folder": "INBOX",
                                                      "content": base64.b64encode(mbox).decode()}).json()["job"])
    assert done["done"] == 2 and [c for c, _ in made].count("email:upload") == 2
    done = wait(client.post("/api/mail/export", json={"account": "a@x.org", "folder": "INBOX"}).json()["job"])
    assert done["done"] == 2 and (folder / "a@x.org-INBOX.mbox").read_text().count("Subject: s") == 2
    assert client.post("/api/mail/raw", json={"letter": LETTER}).json()["content"]


def test_invitation(page, monkeypatch):
    client, made, _ = page
    card = client.post("/api/mail/invite", json={"letter": LETTER}).json()
    assert card["title"] == "Lunch" and card["who"] == "anna@x.org" and card["method"] == "REQUEST"
    answers = []

    async def send(args, _rp):
        answers.append(args)
        return {"text": "Sent"}

    async def draft(workspace, event_id, kind, **kw):
        return {"address": "a@x.org", "to": ["anna@x.org"], "subject": "Accepted", "text": "t", "path": "p", "contentType": "text/calendar"}

    from app import invitations, user_calendar
    monkeypatch.setattr(email_plugin, "email_send", send)
    monkeypatch.setattr(invitations, "take_in", lambda *a, **k: "")
    monkeypatch.setattr(invitations, "draft", draft)
    monkeypatch.setattr(user_calendar, "find_by_uid", lambda w, uid: {"id": "e1"})
    assert client.post("/api/mail/invite-answer", json={"letter": LETTER, "status": "accepted"}).json() == {"ok": True}
    assert answers[0]["to"] == ["anna@x.org"] and answers[0]["attachments"][0]["filename"] == "invite.ics"


def test_catspace(page, monkeypatch, tmp_path):
    client, _, _ = page
    drive = tmp_path / "drive"
    drive.mkdir()

    async def mounted():
        return drive

    monkeypatch.setattr(mail_extra, "_catspace", mounted)
    first = client.post("/api/mail/to-catspace", json={"letter": LETTER, "index": 0}).json()["path"]
    second = client.post("/api/mail/to-catspace", json={"letter": LETTER, "index": 0}).json()["path"]
    assert first.endswith("i.ics") and second.endswith("i (2).ics")


def test_aliases_and_send_as(page):
    from app import mail_compose

    mail_compose.WORKSPACE_DIR = str(page[2])
    client, made, _ = page
    client.post("/api/mail/identity", json={"id": "a@x.org", "name": "Kostia", "aliases": ["sales@x.org", "bad"]})
    assert mail_compose.identities()["a@x.org"]["aliases"] == ["sales@x.org"]
