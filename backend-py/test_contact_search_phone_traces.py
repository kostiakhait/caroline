"""contact_search does not stop at an empty address book: the owner's phones hold contacts and texts too (2026-12-17)."""
import asyncio
import json

from app.plugins import companion_contacts_store as cs
from app.plugins import companion_sms_store as ss
from app.plugins import contacts_plugin as cp


def _empty_book(monkeypatch):
    async def book(command, doing, **params):
        return {"status": "empty"}

    monkeypatch.setattr(cp, "_address_book", book)


def _workspace(monkeypatch, tmp_path):
    monkeypatch.setattr("app.workspace_dir.WORKSPACE_DIR", str(tmp_path))


def test_a_name_in_a_text_gives_the_number(monkeypatch, tmp_path):
    _empty_book(monkeypatch)
    _workspace(monkeypatch, tmp_path)
    store = ss._empty_store()
    ss.merge_messages(store, "dev", "+19198054708", [
        {"id": 1, "threadId": 7, "address": "+12063533568", "body": "Hi Alexander, are you free?", "date": 1, "type": "sent"}])
    ss.save_store(str(tmp_path), store)
    out = asyncio.run(cp.contact_search({"query": "Alexander"}, None))["text"]
    assert "+12063533568" in out and "No contact in the address book" in out


def test_a_phone_contact_is_found(monkeypatch, tmp_path):
    _empty_book(monkeypatch)
    _workspace(monkeypatch, tmp_path)
    store = cs._empty_store()
    cs.replace_device_contacts(store, "dev", "+19198054708", [{"name": "Alexander Mamishev", "numbers": ["+12063533568"]}])
    cs.save_store(str(tmp_path), store)
    out = asyncio.run(cp.contact_search({"query": "mamishev"}, None))["text"]
    assert "+12063533568" in out


def test_nothing_anywhere_tells_where_else_to_look(monkeypatch, tmp_path):
    _empty_book(monkeypatch)
    _workspace(monkeypatch, tmp_path)
    out = asyncio.run(cp.contact_search({"query": "Nobody"}, None))["text"]
    assert "dialogue" in out and "no number" in out
