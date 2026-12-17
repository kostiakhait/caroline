"""Conversations and Caroline in the mail page (app/mail_caroline.py)."""
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import mail_api, mail_caroline, mail_reports
from app.plugins import email_credentials, email_plugin, voice_api

LETTER = json.dumps(["a@x.org", "INBOX", "5"])


@pytest.fixture
def page(monkeypatch, tmp_path):
    made = []
    heads = {"INBOX": [{"uid": "5", "from": "Анна <anna@x.org>", "to": "a@x.org", "subject": "Re: Договор", "messageId": "<2>",
                        "date": "Wed, 16 Dec 2026 10:00:00 +0000", "flags": []},
                       {"uid": "4", "from": "other@y.org", "to": "a@x.org", "subject": "Договор", "messageId": "<9>"}],
             "Sent": [{"uid": "1", "from": "a@x.org", "to": "anna@x.org", "subject": "Договор", "messageId": "<1>",
                       "date": "Tue, 15 Dec 2026 10:00:00 +0000", "flags": ["\\Seen"]}]}

    async def call_v2(command, **params):
        made.append((command, params))
        if command == "email:getMessage":
            return {"from": "anna@x.org", "to": "a@x.org", "subject": "Re: Договор"}
        if command == "email:listMessages":
            return {"messages": heads[params["folder"]]}
        return {}

    async def with_session(work):
        return await work("s")

    async def fill(args):
        return {"password": "p", "imapHost": "imap.x.org", **args}

    monkeypatch.setattr(email_plugin, "call_v2", call_v2)
    monkeypatch.setattr(email_plugin._sessions, "with_session", with_session)
    monkeypatch.setattr(email_credentials, "fill", fill)
    monkeypatch.setattr(email_credentials, "remember_after_success", lambda args: None)
    monkeypatch.setattr(mail_caroline, "WORKSPACE_DIR", str(tmp_path))
    mail_api._state.update(at=time.monotonic(), version=0, accounts=["a@x.org"], problems={}, names={},
                           counts={"a@x.org": {"inbox": "INBOX", "sent": "Sent", "folders": ["INBOX", "Sent"]}})
    app = FastAPI()
    app.include_router(mail_api.router)
    with TestClient(app) as client:
        yield client, made, str(tmp_path)


def test_the_conversation_is_one_other_side(page):
    client, _, _ = page
    found = client.post("/api/mail/thread", json={"letter": LETTER}).json()["letters"]
    assert [(m["mine"], json.loads(m["id"])[1]) for m in found] == [(True, "Sent"), (False, "INBOX")]


def test_waiting_and_reaction(page):
    client, made, workspace = page
    mail_reports._save(workspace, {"a@x.org|INBOX|5": {"important": True, "from": "Visa <v@x.org>", "subject": "docs"}})
    waiting = client.get("/api/mail/waiting").json()["letters"]
    assert waiting[0]["from"] == "Visa" and waiting[0]["address"] == "v@x.org"
    client.post("/api/mail/reacted", json={"letter": waiting[0]["id"]})
    assert client.get("/api/mail/waiting").json()["letters"] == []
    assert [p["flag"] for c, p in made if c == "email:markFlag"] == ["\\Seen"]


def test_asking_her(page):
    client, _, _ = page
    asked = []

    class Session:
        def submit_or_try_small_model(self, text):
            asked.append(text)

    mail_caroline.SESSIONS.clear()
    assert client.post("/api/mail/ask", json={"letter": LETTER, "question": "Коротко"}).status_code == 503
    mail_caroline.SESSIONS["1"] = Session()
    assert client.post("/api/mail/ask", json={"letter": LETTER, "question": "Коротко"}).json() == {"ok": True}
    assert asked[0].startswith("Коротко") and "uid 5" in asked[0]
    mail_caroline.SESSIONS.clear()


def test_help_with_the_text(page, monkeypatch):
    client, _, _ = page

    async def agent(name, module, given):
        __import__(module)
        return {"status": "ok", "output": {"text": given["text"].upper()}}

    monkeypatch.setattr(voice_api, "_run_local_microagent", agent)
    assert client.post("/api/mail/write-help", json={"instruction": "x", "text": "hi"}).json() == {"text": "HI"}
