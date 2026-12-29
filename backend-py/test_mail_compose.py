"""Writing letters in the mail page (app/mail_compose.py): drafts, the outbox, replies, attachments, moving."""
import asyncio
import base64
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import mail_api, mail_compose
from app.plugins import email_credentials, email_plugin

ID = "0" * 32


@pytest.fixture
def page(monkeypatch, tmp_path):
    made, fail = [], []

    async def call_v2(command, **params):
        made.append((command, params))
        if command == "email:send" and fail:
            raise fail.pop()
        if command == "email:getMessage":
            return {"from": "Анна <anna@x.org>", "to": "a@x.org, b@x.org", "cc": "c@x.org", "subject": "Договор",
                    "messageId": "<1@x>", "references": [], "html": "<p>привет</p>", "text": None,
                    "attachments": [{"index": 0, "filename": "d.pdf"}]}
        if command == "email:downloadAttachment":
            return {"filename": "d.pdf", "contentType": "application/pdf", "content": "QUJD"}
        if command == "email:listFolders":
            return {"folders": ["INBOX", "Junk"], "spam": "Junk"}
        if command == "email:send":
            return {"messageId": "<2@x>"}
        return {}

    async def with_session(work):
        return await work("s")

    async def fill(args):
        return {"password": "p", "imapHost": "imap.x.org", "smtpHost": "smtp.x.org", **args}

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(email_plugin, "call_v2", call_v2)
    monkeypatch.setattr(email_plugin._sessions, "with_session", with_session)
    monkeypatch.setattr(email_plugin, "upsert_contacts_from_emails", nothing)
    monkeypatch.setattr(email_credentials, "fill", fill)
    monkeypatch.setattr(email_credentials, "remember_after_success", lambda args: None)
    monkeypatch.setattr(mail_compose, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(mail_compose, "ensure_worker", lambda: None)          # the test sends by hand
    mail_api._state.update(at=time.monotonic(), version=0, accounts=[], counts={}, problems={}, names={})
    app = FastAPI()
    app.include_router(mail_api.router)
    with TestClient(app) as client:
        yield client, made, fail


def _sent(made):
    return [p for c, p in made if c == "email:send"]


def test_write_undo_send(page):
    client, made, _ = page
    client.post("/api/mail/draft", json={"id": ID, "account": "a@x.org", "to": ["Анна <anna@x.org>"], "subject": "s",
                                          "text": "hi", "html": '<p>hi<img src="data:image/png;base64,QUJD"></p>'})
    attached = client.post("/api/mail/attach", json={"id": ID, "account": "a@x.org", "name": "../x.txt", "content": "QUJD"}).json()
    assert attached["name"] == "x.txt" and attached["size"] == 3
    client.post("/api/mail/identity", json={"id": "a@x.org", "name": "Костя"})
    client.post("/api/mail/send", json={"id": ID})
    asyncio.run(mail_compose.send_due())
    assert not _sent(made)                                          # the undo time has not passed
    assert client.post("/api/mail/cancel", json={"id": ID}).status_code == 200
    client.post("/api/mail/send", json={"id": ID})
    asyncio.run(mail_compose.send_due(time.time() + 60))
    sent = _sent(made)[0]
    assert sent["to"][0].endswith("<anna@x.org>") and sent["from"].endswith("<a@x.org>") and sent["plainText"] == "hi"
    assert "cid:" in sent["text"] and sent["inlineImages"][0]["content"] == "QUJD"
    assert base64.b64decode(sent["attachments"][0]["content"]) == b"ABC"
    assert client.get("/api/mail/drafts").json()["drafts"] == []


def test_a_failed_letter_stays_and_no_network_waits(page):
    client, made, fail = page
    client.post("/api/mail/draft", json={"id": ID, "account": "a@x.org", "to": ["b@x.org"], "subject": "s", "text": "t"})
    client.post("/api/mail/send", json={"id": ID})

    class ConnectError(Exception):
        pass

    fail.append(ConnectError("no network"))
    asyncio.run(mail_compose.send_due(time.time() + 60))
    assert mail_compose.load(ID)["state"] == "queued"
    fail.append(RuntimeError("the address was refused"))
    asyncio.run(mail_compose.send_due(time.time() + 600))
    kept = mail_compose.load(ID)
    assert kept["state"] == "failed" and "refused" in kept["error"]
    mail_compose._store({**kept, "state": "sending"})
    asyncio.run(mail_compose.send_due())
    assert mail_compose.load(ID)["state"] == "interrupted" and len(_sent(made)) == 2


def test_reply_and_forward(page):
    client, made, _ = page
    letter = json.dumps(["a@x.org", "INBOX", "5"])
    reply = client.post("/api/mail/compose", json={"mode": "replyAll", "letter": letter}).json()
    assert reply["to"] == ["anna@x.org"] and set(reply["cc"]) == {"b@x.org", "c@x.org"}
    assert reply["subject"] == "Re: Договор" and reply["inReplyTo"] == "<1@x>" and reply["quote"]["text"] == "привет"
    forward = client.post("/api/mail/compose", json={"mode": "forward", "letter": letter}).json()
    assert forward["subject"] == "Fwd: Договор" and forward["files"][0]["name"] == "d.pdf" and not forward["to"]
    client.post("/api/mail/draft", json={**{k: reply[k] for k in ("id", "account", "to", "cc", "subject", "inReplyTo",
                                                                  "references", "answers")}, "text": "да"})
    client.post("/api/mail/send", json={"id": reply["id"]})
    asyncio.run(mail_compose.send_due(time.time() + 60))
    assert [p["flag"] for c, p in made if c == "email:markFlag"] == ["\\Answered"]


def test_no_recipient_and_moving(page):
    client, made, _ = page
    client.post("/api/mail/draft", json={"id": ID, "account": "a@x.org", "subject": "s"})
    assert client.post("/api/mail/send", json={"id": ID}).status_code == 400
    letter = json.dumps(["a@x.org", "INBOX", "5"])
    for to in ("trash", "junk", "archive"):
        assert client.post("/api/mail/move", json={"letter": letter, "to": to}).json() == {"ok": True}
    assert [p.get("destFolder") for c, p in made if c == "email:moveMessage"] == ["Junk", "Archive"]
    assert [p["path"] for c, p in made if c == "email:createFolder"] == ["Archive"]
    assert client.post("/api/mail/file", json={"letter": letter, "index": 0}).json()["content"] == "QUJD"
