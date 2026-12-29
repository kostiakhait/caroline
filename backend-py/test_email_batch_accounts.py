"""The batch mail tools take an address string for an account and name an entry of the wrong shape instead of
dying with "'str' object has no attribute 'get'" (2026-12-15, 2026-12-18)."""
import asyncio
import json

from app.plugins import email_batch_plugin as batch


def run(coro):
    return asyncio.run(coro)


def test_list_batch_accepts_address_strings(monkeypatch):
    seen = []

    async def fake_list(args, _rp):
        seen.append(args)
        return {"text": json.dumps([{"uid": 1}])}

    monkeypatch.setattr(batch, "email_list_messages", fake_list)
    out = run(batch.email_list_messages_batch({"accounts": ["a@x.org", {"address": "b@x.org", "label": "B"}]}, None))
    assert not out.get("is_error")
    assert [c["address"] for c in seen] == ["a@x.org", "b@x.org"]
    assert "2/2 succeeded" in out["text"]


def test_list_batch_names_an_entry_it_cannot_read():
    out = run(batch.email_list_messages_batch({"accounts": ["a@x.org", 5]}, None))
    assert out["is_error"] and "5" in out["text"]


def test_list_batch_single_string_is_one_account(monkeypatch):
    async def fake_list(args, _rp):
        return {"text": "[]"}

    monkeypatch.setattr(batch, "email_list_messages", fake_list)
    assert not run(batch.email_list_messages_batch({"accounts": "a@x.org"}, None)).get("is_error")


def test_mark_batch_names_a_string_entry_and_goes_on(monkeypatch):
    done = []

    async def fake_mark(item, _rp):
        done.append(item)
        return {"text": "ok"}

    monkeypatch.setattr(batch, "email_mark", fake_mark)
    out = run(batch.email_mark_batch({"items": ["oops", {"address": "a@x.org", "folder": "INBOX", "uid": 1}]}, None))
    assert len(done) == 1
    assert "1/2 succeeded" in out["text"] and "must be an object" in out["text"]
