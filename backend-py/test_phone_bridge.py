"""RoCat on a phone (app/plugins/_phone_bridge.py): her companion tools reach this phone through RoCat's loopback bridge,
and companion_api answers for this phone here instead of through the server. A fake bridge on loopback stands for
RocatPhoneBridge.java; no account, no server."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp import web

TOKEN = "t0ken"


async def _fake_bridge(calls: list[tuple[str, Any]]) -> tuple[web.AppRunner, str]:
    async def handle(request: web.Request) -> web.Response:
        if request.headers.get("x-rocat-token") != TOKEN:
            return web.json_response({"error": "token"}, status=401)
        body = await request.json()
        calls.append((request.path, body))
        if request.path == "/info":
            return web.json_response({"model": "Pixel", "sims": [{"subId": 3, "slot": 0, "number": "+15550001",
                                                                  "defaultSms": True}], "missing": []})
        if request.path == "/sms/send":
            return web.json_response({"ok": True})
        if request.path == "/sms/dump":
            return web.json_response({"messages": [{"threadId": "1", "address": "+1555", "body": "hi", "date": 5,
                                                    "type": "inbox", "read": False}]})
        if request.path == "/contacts/search":
            if body.get("query") == "nope":
                return web.json_response({"error": "permission", "message": "allow it"}, status=403)
            return web.json_response([{"name": "Ann", "numbers": ["+1555"]}])
        return web.json_response({"error": "no such operation"}, status=404)

    app = web.Application()
    app.router.add_post("/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
    return runner, f"http://127.0.0.1:{port}"


@pytest.fixture
def phone(monkeypatch: pytest.MonkeyPatch, tmp_path: Any):
    from app.plugins import _phone_bridge as pb

    monkeypatch.setattr(pb, "ON_PHONE", True)
    monkeypatch.setattr(pb, "_device_id", None)
    return pb, str(tmp_path)


def test_bridge_operations_and_local_device(phone: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    pb, ws = phone

    async def run() -> None:
        calls: list[tuple[str, Any]] = []
        runner, url = await _fake_bridge(calls)
        try:
            monkeypatch.setenv("CAROLINE_PHONE_BRIDGE", url)
            monkeypatch.setenv("CAROLINE_PHONE_BRIDGE_TOKEN", TOKEN)
            assert pb.enabled()
            me = await pb.info()
            assert me == {"phoneNumber": "+15550001", "model": "Pixel", "sims": me["sims"]}
            assert await pb.operation("contacts", "search", {"query": "an"}) == [{"name": "Ann", "numbers": ["+1555"]}]
            with pytest.raises(pb.PhonePermissionError, match="allow it"):
                await pb.operation("contacts", "search", {"query": "nope"})
            assert (await pb.dump_sms(None))[0]["body"] == "hi"
            device = pb.local_device_id(ws)
            assert device and pb.local_device_id(ws) == device and pb.is_local(ws, device)

            from app.plugins import companion_api as api

            sent = await api.send_sms(ws, "tab", device, "+1555", "hello", None, sub_id=3)
            assert sent == {"ok": True}
            assert ("/sms/send", {"to": "+1555", "text": "hello", "subId": 3}) in calls
            found = await api.request_response(ws, "tab", device, "contacts", {"op": "search", "query": "an"}, None)
            assert found[0]["name"] == "Ann"
        finally:
            await runner.cleanup()

    asyncio.run(run())


def test_pending_requests_skip_answered_and_expired() -> None:
    from app.plugins._phone_bridge import _pending

    entries = {"a": {"op": "list"}, "b": {"op": "list", "expiresAt": 10}, "c": {"op": "search"}, "d": "junk"}
    assert [op for op, _ in _pending(entries, {"c"}, 100.0)] == ["a"]
    assert [op for op, _ in _pending({"x": {}, "y": {}}, set(), 0)] == ["y", "x"]


def test_off_a_phone_nothing_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    from app.plugins import _phone_bridge as pb

    monkeypatch.setattr(pb, "ON_PHONE", False)
    monkeypatch.setenv("CAROLINE_PHONE_BRIDGE", "http://127.0.0.1:1")
    monkeypatch.setenv("CAROLINE_PHONE_BRIDGE_TOKEN", TOKEN)
    assert not pb.enabled()
    assert pb.local_device_id(str(tmp_path)) is None
    assert pb.start_phone_responder(str(tmp_path)) == []
