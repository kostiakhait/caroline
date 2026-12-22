"""The mail tools over the server's mail client commands: filters, several letters at once, POP3, drafts, the schemas."""
import asyncio
import json

import pytest

from app import mail_watch
from app.plugins import email_credentials, email_plugin
from app.plugins.loader import schema_with_optionals

IMAP = {"address": "a@x.org", "password": "p", "imapHost": "imap.x.org"}
POP = {"address": "a@x.org", "password": "p", "popHost": "pop.x.org", "popPort": 995}


@pytest.fixture
def calls(monkeypatch):
    made = []
    answers = {}

    async def call_v2(command, **params):
        made.append((command, params))
        return answers.get(command, {})

    async def with_session(work):
        return await work("s")

    monkeypatch.setattr(email_plugin, "call_v2", call_v2)
    monkeypatch.setattr(email_plugin._sessions, "with_session", with_session)
    monkeypatch.setattr(email_credentials, "remember_after_success", lambda args: None)
    return made, answers


def test_filters_reach_the_server(calls):
    made, _ = calls
    asyncio.run(email_plugin.email_list_messages(
        {**IMAP, "sender": "boss", "hasAttachments": False, "beforeUid": 40, "preview": True, "text": None}, None))
    sent = made[0][1]
    assert sent["from"] == "boss" and sent["hasAttachments"] is False and sent["beforeUid"] == 40 and sent["preview"]
    assert "text" not in sent and sent["imapServer"] == "imap.x.org"


def test_pop3_mailbox(calls):
    made, answers = calls
    asyncio.run(email_plugin.email_list_messages(dict(POP), None))
    sent = made[0][1]
    assert sent["protocol"] == "pop3" and sent["popServer"] == "pop.x.org" and "imapServer" not in sent
    answers["email:listMessages"] = {"total": 12, "messages": []}
    assert asyncio.run(email_plugin.email_latest_uid("a@x.org", "p", None, creds=POP)) == 12
    with pytest.raises(ValueError):
        asyncio.run(email_plugin.email_move({**POP, "folder": "INBOX", "uid": "u1", "destFolder": "Old"}, None))


def test_several_letters_at_once(calls):
    made, _ = calls
    asyncio.run(email_plugin.email_delete({**IMAP, "folder": "INBOX", "uids": [1, 2]}, None))
    asyncio.run(email_plugin.email_delete({**IMAP, "folder": "INBOX", "uid": 3}, None))
    assert made[0][1]["uids"] == [1, 2] and made[1][1]["uid"] == 3 and "uids" not in made[1][1]


def test_discovered_settings_are_the_tools_parameters(calls):
    _, answers = calls
    answers["email:discover"] = {"settings": {
        "pop3": {"host": "pop.x.org", "port": 110, "security": "starttls", "user": "a"},
        "smtp": {"host": "smtp.x.org", "port": 465, "security": "tls", "user": "a@x.org"}}}
    found = json.loads(asyncio.run(email_plugin.email_discover({"address": "a@x.org"}, None))["text"])
    assert found == {"popHost": "pop.x.org", "popPort": 110, "popSecurity": "starttls", "user": "a",
                     "smtpHost": "smtp.x.org", "smtpPort": 465}


def test_pop3_watch_tells_only_new_letters(tmp_path, monkeypatch):
    told, letters = [], [{"uid": "b", "from": "x", "important": True, "reportCode": "new"}]

    async def listing(args, _rp):
        return {"text": json.dumps(letters)}

    monkeypatch.setattr(mail_watch, "mailboxes", lambda w: [("a@x.org", "caroline", dict(POP))])
    asyncio.run(mail_watch.tick(str(tmp_path), told.append, list_messages=listing))
    assert not told                                       # the first reading only records where the mailbox stands
    letters.insert(0, {"uid": "a", "from": "y", "important": True, "reportCode": "new"})
    asyncio.run(mail_watch.tick(str(tmp_path), told.append, list_messages=listing))
    assert len(told) == 1 and "uid a" in told[0]


def test_every_tool_has_a_schema():
    for tool in email_plugin.PLUGIN.tools:
        schema = schema_with_optionals(tool.input_schema)
        assert schema, tool.name
    names = {t.name for t in email_plugin.PLUGIN.tools}
    assert {"email_discover", "email_save_draft", "email_wait_for_new_mail"} <= names
    saved = next(t for t in email_plugin.PLUGIN.tools if t.name == "email_save_draft")
    assert schema_with_optionals(saved.input_schema)["required"] == ["address"]


@pytest.mark.parametrize("tool", ["email_get_message", "email_get_thread", "email_download_attachment"])
def test_a_letter_call_without_uid_says_what_it_needs_and_where_to_get_it(calls, monkeypatch, tool):
    """22.12: email_get_message without `uid` failed with a bare "'uid'"."""
    monkeypatch.setattr(email_credentials, "fill", _same)
    handler = getattr(email_plugin, tool)
    with pytest.raises(ValueError) as err:
        asyncio.run(handler({**IMAP, "folder": "INBOX", "uid": None}, None))
    assert "`uid`" in str(err.value) and "email_list_messages" in str(err.value)
    assert not calls[0]   # nothing was asked of the server


def test_email_send_says_at_once_that_an_answer_goes_through_email_send_reply():
    send = next(t for t in email_plugin.PLUGIN.tools if t.name == "email_send")
    assert send.description.startswith("Sends a NEW email. An answer to a letter is never sent with this tool: use email_send_reply")


async def _same(args):
    return args
