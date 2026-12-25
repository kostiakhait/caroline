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
