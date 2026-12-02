"""The mail watch (app/mail_watch.py): important new letters are told as they arrive, once; the rest is not."""

import asyncio
import json

from app import mail_reports, mail_watch
from app.plugins import email_credentials


def _setup(tmp_path, monkeypatch):
    ws = str(tmp_path)
    (tmp_path / "wizard.json").write_text(json.dumps({"emailRoles": {"me@x.org": "owner", "nobox@x.org": "owner"}}), encoding="utf-8")
    monkeypatch.setattr(email_credentials, "load_local",
                        lambda address: {"password": "p", "imapHost": "imap.x.org"} if address == "me@x.org" else None)
    return ws


def test_only_important_new_letters_are_told_once(tmp_path, monkeypatch):
    ws = _setup(tmp_path, monkeypatch)
    inbox = [{"uid": 10, "from": "a@b", "subject": "old"}]
    calls = []

    async def list_messages(args, _rp):
        calls.append(args)
        out = []
        for m in inbox:
            entry = mail_reports.load(ws).get(mail_reports.key_of("me@x.org", "INBOX", m)) or {}
            important = m["subject"].startswith("URGENT")
            out.append({**m, "important": important, "reportCode": "done" if entry.get("reports") else ("new" if important else "skip")})
        return {"text": json.dumps(out)}

    async def latest_uid(address, password, imap_host, folder):
        return max(m["uid"] for m in inbox)

    run = lambda: asyncio.run(mail_watch.tick(ws, told.append, list_messages, latest_uid))
    told = []
    run()
    assert told == [] and calls[0]["password"] == "p" and len(calls) == 1      # first reading; no mailbox without creds
    run()
    assert len(calls) == 1                                                     # nothing new: the list is not read
    inbox += [{"uid": 11, "from": "visa@centre", "subject": "URGENT documents in 3 days"},
              {"uid": 12, "from": "shop@x", "subject": "Sale"}]
    run()
    assert len(told) == 1 and "URGENT documents" in told[0] and "waiting for his reaction" in told[0]
    assert mail_reports.load(ws)[mail_reports.key_of("me@x.org", "INBOX", {"uid": 11})]["reports"] == 1
    told.clear()
    run()
    assert told == []                                                          # nothing twice
