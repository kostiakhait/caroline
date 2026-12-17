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
