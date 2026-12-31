"""The mail page's requests (app/mail_api.py) over the server's mail commands."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import mail_api
from app.plugins import email_credentials, email_plugin

CREDS = {"a@x.org": {"address": "a@x.org", "password": "p", "imapHost": "imap.x.org"},
         "b@x.org": {"address": "b@x.org", "password": "p", "popHost": "pop.x.org"}}


@pytest.fixture
def page(monkeypatch):
    made = []

    async def call_v2(command, **params):
        made.append((command, params))
        pop = params.get("protocol") == "pop3"
        if command == "email:listFolders":
            return {"folders": ["INBOX"], "inbox": "INBOX", "names": {"INBOX": "INBOX"},
                    "counts": {"INBOX": {"messages": 3, "unseen": None if pop else 2}}}
        if command == "email:listMessages":
            date = "Tue, 15 Dec 2026 10:00:00 +0000" if pop else "Wed, 16 Dec 2026 10:00:00 +0000"
            return {"messages": [{"uid": "u1" if pop else "7", "from": "Boss <boss@x.org>", "subject": "s", "date": date,
                                  "flags": [], "preview": "hi"}], "nextBeforeUid": None if pop else 7}
        if command == "email:getRaw":
            return {"content": "QUJD"}
        if command == "email:getMessage":
            return {"from": "Boss <boss@x.org>", "to": "a@x.org", "subject": "s", "text": "body", "attachments": []}
        return {}

    async def with_session(work):
        return await work("s")

    async def addresses():
        return sorted(CREDS)

    async def fill(args):
        return dict(CREDS[args["address"]])

    monkeypatch.setattr(email_plugin, "call_v2", call_v2)
    monkeypatch.setattr(email_plugin._sessions, "with_session", with_session)
    monkeypatch.setattr(mail_api, "_addresses", addresses)
    monkeypatch.setattr(email_credentials, "fill", fill)
    monkeypatch.setattr(email_credentials, "remember_after_success", lambda args: None)
    mail_api._state.update(at=0.0, version=0, accounts=[], counts={}, problems={})
    app = FastAPI()
    app.include_router(mail_api.router)
    with TestClient(app) as client:
        yield client, made


def test_the_page(page):
    client, made = page
    assert [a["id"] for a in client.get("/api/mail/accounts").json()["accounts"]] == ["a@x.org", "b@x.org"]
    assert client.get("/api/mail/status").json()["unread"] == 2
    assert client.get("/api/mail/folders").json()["folders"][0]["role"] == "inbox"
    listed = client.post("/api/mail/letters", json={"query": {"account": "", "words": "x"}}).json()
    assert [m["from"] for m in listed["letters"]] == ["Boss", "Boss"] and listed["cursor"] == {"a@x.org": 7}
    assert [m["seen"] for m in listed["letters"]] == [False, True]          # newest first; POP3 has no unread
    one = client.post("/api/mail/letter", json={"letter": listed["letters"][0]["id"]}).json()
    assert one["text"] == "body" and one["address"] == "boss@x.org"
    client.post("/api/mail/mark", json={"letter": one["id"], "flag": "seen", "on": True})
    client.post("/api/mail/mark", json={"letter": listed["letters"][1]["id"], "flag": "seen", "on": True})
    marks = [p for c, p in made if c == "email:markFlag"]
    assert len(marks) == 1 and marks[0]["uid"] == 7 and marks[0]["flag"] == "\\Seen"


def test_letters_are_ordered_by_when_they_came_not_by_the_date_the_sender_wrote(page, monkeypatch):
    client, made = page
    first = email_plugin.call_v2

    async def call_v2(command, **params):
        if command == "email:listMessages" and params.get("protocol") != "pop3":
            made.append((command, params))
            return {"messages": [
                {"uid": "9", "from": "Spam <s@x.org>", "subject": "future", "date": "Mon, 01 Jan 2033 00:00:00 +0000",
                 "received": "Sat, 19 Dec 2026 10:00:00 GMT", "flags": []},
                {"uid": "8", "from": "Boss <boss@x.org>", "subject": "today", "date": "Sun, 20 Dec 2026 09:00:00 +0000",
                 "received": "Sun, 20 Dec 2026 09:00:05 GMT", "flags": []}], "nextBeforeUid": None}
        return await first(command, **params)

    monkeypatch.setattr(email_plugin, "call_v2", call_v2)
    listed = client.post("/api/mail/letters", json={"query": {"account": "a@x.org"}}).json()["letters"]
    assert [m["subject"] for m in listed] == ["today", "future"]
    assert listed[1]["date"] == 1797674400        # the time it came, not 2033


def test_the_next_page_asks_only_mailboxes_that_have_more(page):
    client, made = page
    client.post("/api/mail/letters", json={"query": {"account": "", "cursor": {"a@x.org": 7}}})
    listed = [p for c, p in made if c == "email:listMessages" and p["limit"] != 10]          # not the notices' look
    assert len(listed) == 1 and listed[0]["beforeUid"] == 7


def test_removing_a_mailbox_keeps_its_note(tmp_path, monkeypatch):
    import asyncio

    from app import wizard

    async def notes(strict=False):
        return ["a@x.org", "b@x.org"]

    async def forget(address):
        raise AssertionError("the vault note must stay")

    monkeypatch.setattr(mail_api, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(wizard, "_vault_mailboxes", notes)
    monkeypatch.setattr(email_credentials, "forget", forget)
    mail_api._set_hidden("A@x.org", True)
    assert asyncio.run(mail_api._addresses()) == ["b@x.org"]
    mail_api._set_hidden("a@x.org", False)
    assert asyncio.run(mail_api._addresses()) == ["a@x.org", "b@x.org"]


def test_a_mailbox_added_in_the_page_is_watched_as_the_owners(tmp_path, monkeypatch):
    from app import send_identity, wizard

    monkeypatch.setattr(mail_api, "WORKSPACE_DIR", str(tmp_path))
    wizard.save(str(tmp_path), {"emailRoles": {"car@x.org": "caroline"}})
    mail_api._watch("a@x.org", True)
    mail_api._watch("car@x.org", True)
    assert send_identity.email_roles(str(tmp_path)) == {"car@x.org": "caroline", "a@x.org": "owner"}
    mail_api._watch("a@x.org", False)
    mail_api._watch("car@x.org", False)
    assert send_identity.email_roles(str(tmp_path)) == {"car@x.org": "caroline"}


def test_new_letters_are_told_once(tmp_path, monkeypatch):
    import asyncio

    from app import mail_news

    inbox = [{"uid": "5", "from": "Boss <b@x.org>", "subject": "old", "flags": []}]

    async def server(command, creds, **extra):
        return {"messages": list(inbox)}

    async def creds(address):
        return {"address": address, "password": "p", "imapHost": "h"}

    monkeypatch.setattr(mail_news, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(mail_news, "_server", server)
    monkeypatch.setattr(mail_news, "_creds", creds)
    mail_news._pending.clear()
    look = lambda n: asyncio.run(mail_news.look("a@x.org", {"inbox": "INBOX", "counts": {"INBOX": n}}, {"counts": {"INBOX": n - 1}}))
    look(1)
    assert not mail_news._pending                      # the first look only records
    inbox[:0] = [{"uid": "7", "from": "Boss <b@x.org>", "subject": "new", "flags": []},
                 {"uid": "6", "from": "x@x.org", "subject": "read elsewhere", "flags": ["\\Seen"]}]
    inbox.append({"uid": "2", "from": "x@x.org", "subject": "older, now in view", "flags": []})
    look(2)
    look(3)
    assert [m["subject"] for m in mail_news._pending] == ["new"]
    assert mail_news.quiet("23:30", "22:00", "07:00") and not mail_news.quiet("12:00", "22:00", "07:00")
    mail_news._pending.clear()


def test_folders_are_renamed_and_deleted_but_the_mailboxes_own_stay(page):
    client, made = page
    client.get("/api/mail/folders")
    mail_api._state["counts"]["a@x.org"]["folders"].append("Old")
    assert client.post("/api/mail/folder-delete", json={"account": "a@x.org", "folder": "INBOX"}).status_code == 502
    assert client.post("/api/mail/folder-delete", json={"account": "a@x.org", "folder": "Nope"}).status_code == 502
    assert client.post("/api/mail/folder-rename", json={"account": "a@x.org", "folder": "Old", "to": "New"}).json() == {"ok": True}
    mail_api._state["counts"]["a@x.org"]["folders"].append("Other")
    assert client.post("/api/mail/folder-delete", json={"account": "a@x.org", "folder": "Other"}).json() == {"ok": True}
    sent = [(c, p.get("path"), p.get("newPath")) for c, p in made if c in ("email:renameFolder", "email:deleteFolder")]
    assert sent == [("email:renameFolder", "Old", "New"), ("email:deleteFolder", "Other", None)]


def test_notes_not_up_yet_is_not_an_empty_mailbox_list(monkeypatch, tmp_path):
    import asyncio

    from app import wizard

    async def down(strict=False):
        raise RuntimeError("notes are starting")

    monkeypatch.setattr(wizard, "_vault_mailboxes", down)
    monkeypatch.setattr(mail_api, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(mail_api, "RETRY_FOR_S", 0)
    mail_api._state["vault"] = []
    with pytest.raises(RuntimeError):
        asyncio.run(mail_api._addresses())


def test_order_and_transfer(page, monkeypatch, tmp_path):
    client, made = page
    monkeypatch.setattr(mail_api, "WORKSPACE_DIR", str(tmp_path))
    assert client.post("/api/mail/order", json={"accounts": ["b@x.org", "a@x.org"], "folders": {"a@x.org": ["Z", "INBOX"]}}).json() == {"ok": True}
    assert client.get("/api/mail/order").json() == {"accounts": ["b@x.org", "a@x.org"], "folders": {"a@x.org": ["Z", "INBOX"]}}
    assert [a["id"] for a in client.get("/api/mail/accounts").json()["accounts"]] == ["b@x.org", "a@x.org"]
    client.get("/api/mail/folders")
    mail_api._state["counts"]["b@x.org"]["folders"].append("Kept")
    letter = '["a@x.org", "INBOX", "7"]'
    answer = client.post("/api/mail/transfer", json={"letter": letter, "account": "b@x.org", "folder": "Kept"})
    assert answer.json() == {"ok": True}
    sent = [c for c, _ in made if c in ("email:getRaw", "email:upload", "email:deleteMessage")]
    assert sent == ["email:getRaw", "email:upload", "email:deleteMessage"]
    assert client.post("/api/mail/transfer", json={"letter": letter, "account": "b@x.org", "folder": "Nope"}).status_code == 502


def test_dates_as_they_come_in_the_wild_are_all_read():
    from app.mail_api import _epoch, _uid_of

    base = _epoch("Wed, 16 Dec 2026 10:00:00 +0000")
    assert base > 0
    for text in ("Wed, 16 Dec 2026 10:00:00 +0000 (UTC)", "Wed, 16 Dec 2026 13:00:00 +0300 (MSK)", "Wed, 16 Dec 2026 13:00:00 GMT+3",
                 "16 Dec 2026 10:00:00 +0000", "2026-12-16T10:00:00Z", "2026-12-16 10:00:00+00:00"):
        assert abs(_epoch(text) - base) < 1, text
    assert _epoch("") == 0 and _epoch(None) == 0 and _epoch("nonsense") == 0
    assert _uid_of('["a", "INBOX", "12"]') == 12 and _uid_of("x") == 0


def test_bulk_acts_on_many_letters_with_one_command_per_folder(page, monkeypatch, tmp_path):
    client, made = page
    monkeypatch.setattr(mail_api, "WORKSPACE_DIR", str(tmp_path))
    client.get("/api/mail/folders")
    mail_api._state["counts"]["a@x.org"]["folders"].append("Kept")
    ids = ['["a@x.org", "INBOX", "7"]', '["a@x.org", "INBOX", "8"]', '["a@x.org", "Other", "3"]']
    mail_api._state["counts"]["a@x.org"]["address"] = "a@x.org"
    assert client.post("/api/mail/bulk", json={"letters": ids, "action": "trash"}).json() == {"ok": True, "done": 3}
    deletes = [p for c, p in made if c == "email:deleteMessage"]
    assert [d.get("uids") or [d.get("uid")] for d in deletes] == [[7, 8], [3]]
    made.clear()
    assert client.post("/api/mail/bulk", json={"letters": ids[:2], "action": "seen"}).json()["done"] == 2
    flag = [p for c, p in made if c == "email:markFlag"][0]
    assert flag["uids"] == [7, 8] and flag["flag"] == "\\Seen" and flag["set"] is True
    made.clear()
    import time

    time.sleep(0.2)      # the counts of the touched mailbox are read again behind the answers: let that finish, then name the folder
    mail_api._state["counts"]["a@x.org"]["folders"].append("Kept")
    answer = client.post("/api/mail/bulk", json={"letters": ids[:2], "action": "move", "to": "Kept"}).json()
    assert answer.get("done") == 2, answer
    moved = [p for c, p in made if c == "email:moveMessage"][0]
    assert moved["uids"] == [7, 8] and moved["destFolder"] == "Kept"
    assert client.post("/api/mail/bulk", json={"letters": ids[:1], "action": "move", "to": "Nope"}).status_code == 502
    assert client.post("/api/mail/bulk", json={"letters": ids[:1], "action": "burn"}).status_code == 502


def test_only_the_news_are_asked_for_when_the_page_has_the_rest(page):
    client, made = page
    client.get("/api/mail/folders")
    client.post("/api/mail/letters", json={"query": {"account": "a@x.org", "folder": "INBOX", "newer": {"a@x.org": 7}}})
    asked = [p for c, p in made if c == "email:listMessages"][-1]
    assert asked["afterUid"] == 7


def test_notes_failing_later_keep_the_known_mailboxes_and_failing_first_asks_again(monkeypatch, tmp_path):
    import asyncio

    from app import wizard

    state = {"up": True}

    async def vault(strict=False):
        if not state["up"]:
            raise RuntimeError("HTTP 502 for plugin:call")
        return ["a@x.org", "b@x.org"]

    monkeypatch.setattr(wizard, "_vault_mailboxes", vault)
    monkeypatch.setattr(mail_api, "WORKSPACE_DIR", str(tmp_path))
    (tmp_path / "email-accounts").mkdir()
    (tmp_path / "email-accounts" / "c@x.org.bin").write_bytes(b"x")
    mail_api._state["vault"] = []
    monkeypatch.setattr(mail_api, "RETRY_FOR_S", 0)
    state["up"] = False
    with pytest.raises(RuntimeError):                      # nothing known and a local mailbox only: not shown as the whole list
        asyncio.run(mail_api._addresses())
    state["up"] = True
    assert asyncio.run(mail_api._addresses()) == ["a@x.org", "b@x.org", "c@x.org"]
    state["up"] = False
    assert asyncio.run(mail_api._addresses()) == ["a@x.org", "b@x.org", "c@x.org"]   # the known list stays


def test_a_restart_is_waited_out_not_reported(monkeypatch):
    import asyncio

    calls = {"n": 0}

    async def work():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("HTTP 502 for plugin:call")
        return "ok"

    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    assert asyncio.run(mail_api.retrying(work)) == "ok" and calls["n"] == 3

    async def wrong():
        raise ValueError("wrong password")

    with pytest.raises(ValueError):                         # what stays is reported at once
        asyncio.run(mail_api.retrying(wrong))
    assert mail_api.transient(RuntimeError("HTTP 502")) and mail_api.transient(asyncio.TimeoutError()) and not mail_api.transient(ValueError("login failed"))


def test_a_silent_server_is_tried_twice_not_for_minutes(monkeypatch):
    import asyncio

    calls = {"n": 0}

    async def silent():
        calls["n"] += 1
        raise asyncio.TimeoutError()

    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(mail_api.retrying(silent))
    assert calls["n"] == mail_api.TIMEOUT_TRIES


def test_a_mailbox_without_credentials_is_not_listed_and_one_that_fails_stays(monkeypatch):
    import asyncio

    async def fill(args):
        if args["address"] == "none@x.org":
            raise ValueError('No saved credentials for none@x.org (none kept locally, no "vault:email:none@x.org" note in Notes).')
        if args["address"] == "slow@x.org":
            raise asyncio.TimeoutError()
        return dict(args)

    monkeypatch.setattr(email_credentials, "fill", fill)
    assert asyncio.run(mail_api._with_credentials(["a@x.org", "none@x.org", "slow@x.org"])) == ["a@x.org", "slow@x.org"]


def test_a_new_mailbox_is_made_only_on_navlink_net(page, monkeypatch):
    from app.plugins import ratatosk_own_account

    page = page[0]

    made = []

    async def create(address, password):
        made.append((address, password))
        return True, None

    monkeypatch.setattr(ratatosk_own_account, "_create_mailbox", create)
    assert page.post("/api/mail/create", json={"address": "Cat-1@navlink.net", "password": "longenough1"}).json() == {"ok": True}
    assert made == [("cat-1@navlink.net", "longenough1")]
    for bad in ({"address": "a@gmail.com", "password": "longenough1"}, {"address": "x@navlink.net", "password": "short"}, {"address": "@navlink.net", "password": "longenough1"}):
        assert page.post("/api/mail/create", json=bad).status_code == 400
    assert len(made) == 1


def test_a_failed_mailbox_creation_is_reported(page, monkeypatch):
    from app.plugins import ratatosk_own_account

    page = page[0]

    async def create(address, password):
        return False, "no room"

    monkeypatch.setattr(ratatosk_own_account, "_create_mailbox", create)
    answer = page.post("/api/mail/create", json={"address": "x@navlink.net", "password": "longenough1"})
    assert answer.status_code == 502 and answer.json() == {"error": "no room"}


def test_a_slow_mailbox_keeps_its_folders_instead_of_dropping_off_the_page(page, monkeypatch):
    import asyncio

    client, made = page
    assert {f["account"] for f in client.get("/api/mail/folders").json()["folders"]} == {"a@x.org", "b@x.org"}
    first = email_plugin.call_v2

    async def slow(command, **params):
        if command == "email:listFolders" and params.get("protocol") != "pop3":
            raise asyncio.TimeoutError()
        return await first(command, **params)

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(email_plugin, "call_v2", slow)
    monkeypatch.setattr(mail_api.asyncio, "sleep", no_sleep)
    mail_api._state["at"] = 0.0
    data = client.get("/api/mail/accounts").json()
    assert data["problems"] == {}                       # it worked a minute ago: no trouble shown for one slow answer
    assert {f["account"] for f in client.get("/api/mail/folders").json()["folders"]} == {"a@x.org", "b@x.org"}


def test_the_edit_form_gets_the_servers_but_never_the_password(page):
    client, made = page
    kept = client.post("/api/mail/account", json={"id": "a@x.org"}).json()
    assert kept["hasPassword"] is True and "password" not in kept
    assert kept["incoming"]["host"] == "imap.x.org" and kept["incoming"]["port"] == 993 and kept["incoming"]["user"] == "a@x.org"
    pop = client.post("/api/mail/account", json={"id": "b@x.org"}).json()
    assert pop["incoming"]["kind"] == "pop3" and pop["incoming"]["port"] == 995


def test_an_edit_without_a_new_password_keeps_the_saved_one_and_the_role(page, monkeypatch):
    client, made = page
    touched = []
    monkeypatch.setattr(mail_api, "_watch", lambda address, watched: touched.append(("watch", address)))
    monkeypatch.setattr(mail_api, "_set_hidden", lambda address, hidden: touched.append(("hidden", address)))
    setup = {"incoming": {"kind": "imap", "host": "imap2.x.org", "port": 143, "security": "starttls", "user": "a@x.org"},
             "outgoing": {"kind": "smtp", "host": "smtp2.x.org", "port": 587, "security": "starttls", "user": "a@x.org"}}
    assert client.post("/api/mail/add", json={"address": "a@x.org", "password": "", "setup": setup, "edit": True}).json() == {"ok": True}
    signed = [p for c, p in made if c == "email:listFolders" and p.get("imapServer") == "imap2.x.org"]
    assert signed and signed[0]["password"] == "p" and signed[0]["imapPort"] == 143 and signed[0]["smtpServer"] == "smtp2.x.org"
    assert touched == []

def test_not_signed_in_is_told_in_plain_words_never_a_tools_text():
    from app import mail_api
    from app.plugins.notes_api import NotesApiError
    r = mail_api._fail(NotesApiError("Not logged in yet. Call ensure_squirrelwisdom_login first (notes_login is disabled)."))
    assert r.status_code == 401
    body = r.body.decode()
    assert '"code":"signin"' in body and "ensure_squirrelwisdom_login" not in body
