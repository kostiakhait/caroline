"""Caroline's directory_search: the public directory as the signed-in person, without the service chat address.
Run: python -m pytest test_directory_search_tool.py -q"""
import asyncio
import json

from app.plugins import contacts_plugin as cp


class _Sessions:
    async def with_session(self, fn):
        return await fn("s")


def test_results_are_listed_without_the_chat_address(monkeypatch):
    seen = {}

    async def fake(command, **extra):
        seen.update(command=command, **extra)
        return {"results": [{"nickname": "Tabby", "chat": ["dc-1@t.org"], "email": "", "firstName": "Tab", "lastName": "", "phone": "", "country": "DE"}]}

    monkeypatch.setattr(cp, "_sessions", _Sessions())
    monkeypatch.setattr(cp, "call_v2", fake)
    out = asyncio.run(cp.directory_search({"query": "tab"}, None))
    assert seen["command"] == "directory:search" and seen["query"] == "tab" and seen["session"] == "s"
    assert json.loads(out["text"]) == [{"nickname": "Tabby", "firstName": "Tab", "country": "DE"}]
    assert "dc-1" not in out["text"]


def test_nobody_found(monkeypatch):
    async def fake(command, **extra):
        return {"results": []}
    monkeypatch.setattr(cp, "_sessions", _Sessions())
    monkeypatch.setattr(cp, "call_v2", fake)
    assert "Nobody" in asyncio.run(cp.directory_search({"query": "x"}, None))["text"]
