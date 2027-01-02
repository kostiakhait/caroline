"""Under load a slow tab of the person's browser is waited for, not called hung: TAB_ANSWER_S per tab, the attach has
that much for every tab (owner's values 2026-12-25). A local stand-in for RoCat's DevTools endpoint; no browser.
Run: python -m pytest test_rocat_tabs_slow.py -q"""

import asyncio

from aiohttp import WSMsgType, web

from app.plugins import _rocat_tabs as rt

DELAYS = {"fast": 0.0, "slow": 0.3, "silent": None}   # seconds before the tab answers; None: never


async def _serve(monkeypatch):
    async def listing(request):
        port = request.url.port
        pages = [{"type": "page", "title": name, "url": f"https://{name}.test/", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/page/{name}"}
                 for name in DELAYS]
        return web.json_response(pages + [{"type": "service_worker", "url": "x", "webSocketDebuggerUrl": "ws://none"}])

    async def page(request):
        assert request.headers.get("x-rocat-token") == "tok"
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                break
            delay = DELAYS[request.match_info["name"]]
            await asyncio.sleep(3 if delay is None else delay)   # silent: longer than the TAB_ANSWER_S the test sets
            await ws.send_json({"id": 1, "result": {"result": {"type": "number", "value": 1}}})
        return ws

    app = web.Application()
    app.router.add_get("/json/list", listing)
    app.router.add_get("/page/{name}", page)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", str(port))
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "tok")
    return runner


def test_the_attach_has_the_tab_time_for_every_tab(monkeypatch):
    async def run():
        runner = await _serve(monkeypatch)
        try:
            return await rt.connect_timeout_ms()
        finally:
            await runner.cleanup()

    assert rt.TAB_ANSWER_S == 20.0
    assert asyncio.run(run()) == 3 * 20.0 * 1000   # three pages; the service worker is not a tab


def test_without_the_list_the_attach_still_has_one_tab_time(monkeypatch):
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", "1")
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "tok")
    assert asyncio.run(rt.connect_timeout_ms()) == 20.0 * 1000


def test_a_slow_tab_is_not_hung_a_silent_one_is(monkeypatch):
    monkeypatch.setattr(rt, "TAB_ANSWER_S", 1.0)

    async def run():
        runner = await _serve(monkeypatch)
        try:
            return await rt._hung_tabs()
        finally:
            await runner.cleanup()

    assert asyncio.run(run()) == ["silent (https://silent.test/)"]


def test_hung_tabs_are_closed_and_opened_again_hers_keeps_its_label(monkeypatch):
    """PLAN-AKINAKES-AGENTS 1b: one hung tab must not keep her from the whole browser; the person's own are reopened too."""
    import asyncio
    from app.plugins import _rocat_tabs as rt

    saved, calls = {}, []
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", "1")
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    monkeypatch.setattr(rt, "remembered", lambda: {"play": {"target": "T1", "url": "https://play.google.com/"}})
    monkeypatch.setattr(rt, "_remember", lambda label, entry: saved.update({label: entry}))

    async def fake_calls(http, batch):
        calls.extend(batch)
        return [{}, {"targetId": "T9"}, {}, {"targetId": "P8"}]

    monkeypatch.setattr(rt, "_browser_calls", fake_calls)
    hung = [{"id": "T1", "url": "https://play.google.com/x"}, {"id": "P7", "url": "https://navlink.net/admin"}]
    rest = asyncio.run(rt._reopen_hung_tabs(hung))
    assert [m for m, _ in calls] == ["Target.closeTarget", "Target.createTarget"] * 2
    assert calls[2][1]["targetId"] == "P7" and calls[3][1]["url"] == "https://navlink.net/admin"
    assert saved == {"play": {"target": "T9", "url": "https://play.google.com/"}}
    assert rest == []


def test_a_silent_tab_is_woken_before_anything_is_closed(monkeypatch):
    """Owner's diagnosis 2026-12-28: a tab behind others is frozen, not broken -- it is woken over the browser's own
    Page.setWebLifecycleState, and a woken tab that answers is not closed."""
    import asyncio
    from app.plugins import _rocat_tabs as rt

    sent = []

    class WS:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def send_json(self, m): sent.append(m)
        async def receive(self): return None

    class Http:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        def ws_connect(self, url): return WS()

    import aiohttp
    monkeypatch.setattr(aiohttp, "ClientSession", Http)
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", "1")
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    asyncio.run(rt._wake([{"id": "P7", "url": "https://navlink.net/admin", "webSocketDebuggerUrl": "ws://x"}]))
    assert sent == [{"id": 1, "method": "Page.setWebLifecycleState", "params": {"state": "active"}}]


def test_the_pause_after_a_failed_attach_says_the_turn_goes_on(monkeypatch):
    """Owner's word 2026-12-28: the pause stays, but it is said that the turn goes on and when the next try is."""
    monkeypatch.setattr(rt, "_waiting_until", 0.0)
    monkeypatch.setattr(rt, "_failed", None)
    assert rt.retry_note() == ""
    monkeypatch.setattr(rt, "_failed", (rt.time.monotonic(), "busy"))
    assert "will go on" in rt.retry_note() and "s" in rt.retry_note()
    monkeypatch.setattr(rt, "_waiting_until", rt.time.monotonic() + 5)
    note = rt.retry_note()
    assert "goes on" in note and ("5 s" in note or "6 s" in note)
    monkeypatch.setattr(rt, "_waiting_until", 0.0)
    monkeypatch.setattr(rt, "_failed", (rt.time.monotonic() - rt.FAIL_MEMORY_S - 1, "busy"))
    assert rt.retry_note() == ""


def test_her_own_accounts_live_in_their_own_profiles(monkeypatch):
    """Owner 2026-12-31: her WhatsApp tab in his profile showed his chats as hers. Her own accounts open in a RoCat
    profile of their own, his never in one of those, hers never in his."""
    import asyncio
    from app.plugins import _rocat_tabs as rt

    assert rt.account_context("whatsapp_self") == "rocat-account:whatsapp_self"
    assert rt.account_context("messenger_self") == "rocat-account:messenger_self"
    assert rt.account_context("whatsapp_owner") is None
    entries = {"whatsapp_self": {"target": "A", "context": "CTX-HERS"}, "whatsapp_owner": {"target": "B", "context": "CTX-HIS"}}
    monkeypatch.setattr(rt, "remembered", lambda: entries)
    infos = {"hers": {"targetId": "A", "browserContextId": "CTX-HERS"}, "his": {"targetId": "B", "browserContextId": "CTX-HIS"}}

    async def info(page):
        return infos[page]

    monkeypatch.setattr(rt, "_target_info", info)
    fits = lambda label, page: asyncio.run(rt._fits(label, page))  # noqa: E731
    assert fits("whatsapp_self", "hers") and not fits("whatsapp_self", "his")
    assert fits("whatsapp_owner", "his") and not fits("whatsapp_owner", "hers")
    assert not fits("some-site", "hers")
