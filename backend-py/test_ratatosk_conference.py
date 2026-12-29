"""ratatosk_create_conference: a free meeting asks the conference token service for a room; a conversation's
conference is its g:<groupId> room, only for a member. No network: the service and the session are faked."""

from __future__ import annotations

import asyncio
import json

import httpx

from app.plugins import ratatosk_api, ratatosk_plugin


def run(coro):
    return asyncio.run(coro)


def _fake_session(monkeypatch, conversations=()):
    async def resolve(account):
        return "SESSION", "me@example.org"

    monkeypatch.setattr(ratatosk_plugin, "resolve_ratatosk_session", resolve)


def _fake_service(monkeypatch, handler):
    real = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs.pop("verify", None)
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(ratatosk_api.httpx, "AsyncClient", client)


def test_new_meeting_link(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"room": "r:abc123"})

    _fake_session(monkeypatch)
    _fake_service(monkeypatch, handler)
    out = json.loads(run(ratatosk_plugin.ratatosk_create_conference({"account": "owner"}, None))["text"])
    assert seen == {"url": "https://vconf.partners.solutions/livekit/conf/rooms", "body": {"session": "SESSION", "e2ee": True}}
    assert out["room"] == "r:abc123"
    link, key = out["link"].split("#k=")
    assert link == "https://www.squirrelwisdom.com/portal/conf.html?room=r%3Aabc123" and len(key) == 43


def test_service_refusal_is_an_error(monkeypatch):
    _fake_session(monkeypatch)
    _fake_service(monkeypatch, lambda request: httpx.Response(401, json={"detail": "Invalid session"}))
    try:
        run(ratatosk_plugin.ratatosk_create_conference({}, None))
    except ratatosk_api.RatatoskError as exc:
        assert "401" in str(exc) and "Invalid session" in str(exc)
    else:
        raise AssertionError("a refused room must not be reported as created")


def test_tool_registered():
    assert "ratatosk_create_conference" in [t.name for t in ratatosk_plugin.PLUGIN.tools]
