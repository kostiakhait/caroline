"""The mail page's letters kept on this computer (app/mail_cache.py) and "check the mail now" (POST /api/mail/check)."""
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import mail_api, mail_cache, mail_news
from app.plugins import email_credentials, email_plugin

CREDS = {"a@x.org": {"address": "a@x.org", "password": "p", "imapHost": "imap.x.org"},
         "b@x.org": {"address": "b@x.org", "password": "p", "imapHost": "imap.x.org"}}


@pytest.fixture
def page(monkeypatch):
    made, server = [], {"unseen": 2, "uids": ["7", "6"], "fail": False}

    async def call_v2(command, **params):
        made.append((command, params))
        if server["fail"]:
            raise ValueError("wrong password")
        if command == "email:listFolders":
            return {"folders": ["INBOX", "Work"], "inbox": "INBOX", "names": {},
                    "counts": {"INBOX": {"messages": 3, "unseen": server["unseen"]}}}
        if command == "email:listMessages":
            uids = [u for u in server["uids"] if not params.get("afterUid") or int(u) > int(params["afterUid"])]
            return {"messages": [{"uid": u, "from": "Boss <boss@x.org>", "subject": "s" + u, "flags": [],
                                  "date": "Wed, 16 Dec 2026 1%s:00:00 +0000" % u} for u in uids], "nextBeforeUid": 5}
        if command == "email:getMessage":
            return {"from": "Boss <boss@x.org>", "to": "a@x.org", "subject": "s", "text": "body", "attachments": []}
        return {}

    async def with_session(work):
        return await work("s")

    async def addresses():
        return sorted(CREDS)

    async def fill(args):
        return dict(CREDS[args["address"]])

    async def look(address, data, before):
        return None

    monkeypatch.setattr(email_plugin, "call_v2", call_v2)
    monkeypatch.setattr(email_plugin._sessions, "with_session", with_session)
    monkeypatch.setattr(mail_api, "_addresses", addresses)
    monkeypatch.setattr(email_credentials, "fill", fill)
    monkeypatch.setattr(email_credentials, "remember_after_success", lambda args: None)
    monkeypatch.setattr(mail_news, "look", look)
    mail_api._state.update(at=0.0, version=0, accounts=[], counts={}, problems={})
    app = FastAPI()
    app.include_router(mail_api.router)
    with TestClient(app) as client:
        yield client, made, server


def ask(client, **query):
    return client.post("/api/mail/letters", json={"query": {"limit": 50, **query}}).json()


def test_a_folder_read_once_is_shown_from_this_computer_without_a_server(page):
    client, made, _ = page
    assert ask(client, account="a@x.org", folder="INBOX", cached=True)["letters"] is None     # never read: nothing to show
    fresh = ask(client, account="a@x.org", folder="INBOX")
    made.clear()
    kept = ask(client, account="a@x.org", folder="INBOX", cached=True)
    assert [m["id"] for m in kept["letters"]] == [m["id"] for m in fresh["letters"]] and kept["cursor"] == {"a@x.org": 5}
    assert not [c for c, _ in made if c == "email:listMessages"]
    # all inboxes together: every inbox's kept page, newest first
    ask(client)
    together = ask(client, cached=True)["letters"]
    assert {json.loads(m["id"])[0] for m in together} == {"a@x.org", "b@x.org"} and len(together) == 4
    # a search is never answered from the kept pages
    assert ask(client, account="a@x.org", folder="INBOX", words="x", cached=True)["letters"] is None


def test_the_page_actions_change_the_kept_letters_at_once(page):
    client, _, server = page
    ids = [m["id"] for m in ask(client, account="a@x.org", folder="INBOX")["letters"]]
    client.post("/api/mail/mark", json={"letter": ids[0], "flag": "seen", "on": True})
    assert [m["seen"] for m in ask(client, account="a@x.org", folder="INBOX", cached=True)["letters"]] == [True, False]
    client.post("/api/mail/move", json={"letter": ids[0], "to": "trash"})
    assert [m["id"] for m in ask(client, account="a@x.org", folder="INBOX", cached=True)["letters"]] == ids[1:]
    client.post("/api/mail/bulk", json={"letters": ids[1:], "action": "unseen"})
    assert ask(client, account="a@x.org", folder="INBOX", cached=True)["letters"][0]["seen"] is False
    # new letters go on top of the kept ones
    server["uids"] = ["8", "7", "6"]
    ask(client, account="a@x.org", folder="INBOX", newer={"a@x.org": 6})
    assert [json.loads(m["id"])[2] for m in ask(client, account="a@x.org", folder="INBOX", cached=True)["letters"]] == ["8", "7", "6"]
    # a removed mailbox leaves nothing on this computer
    mail_cache.forget_account("a@x.org")      # what /remove calls
    assert mail_cache.get_list("a@x.org", "INBOX") is None


def test_a_letter_read_once_opens_from_this_computer(page, monkeypatch):
    client, made, _ = page
    monkeypatch.setattr(mail_cache, "BODIES_MAX_BYTES", 10**9)
    letter = ask(client, account="a@x.org", folder="INBOX")["letters"][0]["id"]
    first = client.post("/api/mail/letter", json={"letter": letter}).json()
    made.clear()
    assert client.post("/api/mail/letter", json={"letter": letter}).json() == first and not made


def test_the_mailboxes_are_known_after_a_restart_and_read_again_behind(page, monkeypatch):
    client, made, server = page
    client.get("/api/mail/accounts")
    kept = mail_cache.get_state()
    assert sorted(kept["accounts"]) == ["a@x.org", "b@x.org"]
    # a restart: what was kept is answered at once, the servers are asked behind it
    mail_api._state.update(at=0.0, version=0, accounts=[], counts={}, problems={})
    mail_api._load_kept()
    assert mail_api._state["at"] and time.monotonic() - mail_api._state["at"] > mail_api.FRESH_S
    seen = []

    def behind():
        seen.append(1)
        return None

    monkeypatch.setattr(mail_api, "_refresh_in_background", behind)
    assert [a["id"] for a in client.get("/api/mail/accounts").json()["accounts"]] == ["a@x.org", "b@x.org"] and seen


def test_check_now_reads_one_mailbox_or_all_and_says_what_changed(page):
    client, made, server = page
    client.get("/api/mail/accounts")
    version = mail_api._state["version"]
    made.clear()
    server["unseen"] = 5
    answer = client.post("/api/mail/check", json={"account": "b@x.org"}).json()
    assert answer["ok"] and answer["version"] == version + 1
    assert len([c for c, _ in made if c == "email:listFolders"]) == 1
    assert mail_api._state["counts"]["b@x.org"]["counts"]["INBOX"]["unseen"] == 5
    assert mail_api._state["counts"]["a@x.org"]["counts"]["INBOX"]["unseen"] == 2      # the other mailbox was not asked
    assert client.post("/api/mail/check", json={}).json()["ok"]
    assert mail_api._state["counts"]["a@x.org"]["counts"]["INBOX"]["unseen"] == 5
    server["fail"] = True
    failed = client.post("/api/mail/check", json={"account": "a@x.org"})
    assert failed.status_code == 502 and "wrong password" in mail_api._state["problems"]["a@x.org"]
    assert client.post("/api/mail/check", json={"account": "nobody@x.org"}).status_code == 502
