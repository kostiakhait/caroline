"""The relay between Playwright and RoCat's DevTools port (_cdp_relay, 2027-01-01): new pages are attached to without
being stopped, the rest passes untouched, the token is wanted, a closed browser closes the driver's side."""
import asyncio
import json

import aiohttp
import pytest
from aiohttp import web

from app.plugins import _cdp_relay as relay

TOKEN = {"x-rocat-token": "t"}
BIG = '{"id":1,"result":{"data":"' + "x" * 5_000_000 + '"},"sessionId":"A"}'


def _sent(*messages):
    return [json.loads(m) for m in messages]


def test_pages_are_met_without_auto_attach():
    meeting = relay.Meeting()
    auto = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}
    assert _sent(meeting.to_browser(json.dumps({"id": 1, "method": "Target.setAutoAttach", "params": auto}))) == [
        {"id": 1, "method": "Target.setDiscoverTargets", "params": {"discover": True}}]
    assert _sent(meeting.to_browser(json.dumps({"id": 2, "method": "Target.setAutoAttach", "params": auto, "sessionId": "A"}))) == [
        {"id": 2, "method": "Target.setAutoAttach", "params": {**auto, "waitForDebuggerOnStart": False}, "sessionId": "A"}]
    for other in ('{"id":2,"method":"Page.enable"}',
                  json.dumps({"id": 3, "method": "Runtime.evaluate", "params": {"expression": '"Target.setAutoAttach"'}})):
        assert meeting.to_browser(other) == other


def test_an_answer_waits_until_its_page_is_attached():
    meeting = relay.Meeting()

    def told(method, kind, target="T"):
        return meeting.from_browser(json.dumps({"method": method, "params": {"targetInfo": {"targetId": target, "type": kind}}}))

    assert told("Target.targetCreated", "other") == ([], [])
    driver, browser = told("Target.targetInfoChanged", "page")
    attach = json.loads(browser[0])
    assert driver == [] and attach["method"] == "Target.attachToTarget" and attach["params"] == {"targetId": "T", "flatten": True}
    assert told("Target.targetInfoChanged", "page") == ([], [])   # once
    assert told("Target.targetCreated", "iframe", "F") == ([], [])
    answer = '{"id":7,"result":{"targetId":"T"}}'
    assert meeting.from_browser(answer) == ([], [])
    attached = '{"method":"Target.attachedToTarget","params":{"sessionId":"A","waitingForDebugger":false}}'
    assert meeting.from_browser(attached) == ([attached], [])
    page = '{"id":8,"result":{},"sessionId":"A"}'
    assert meeting.from_browser(page) == ([page], [])   # a page's own answers never wait
    assert meeting.from_browser(json.dumps({"id": attach["id"], "result": {"sessionId": "A"}})) == ([answer], [])


def test_passes_both_ways_wants_the_token_and_closes():
    async def go():
        got = []

        async def version(request):
            return web.json_response({"webSocketDebuggerUrl": f"ws://{request.host}/browser"})

        async def browser(request):
            assert request.headers["x-rocat-token"] == "t"
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for message in ws:
                got.append(json.loads(message.data))
                await ws.send_str(BIG)   # a screenshot is bigger than aiohttp's own limit of 4 MB
                if len(got) == 2:
                    break
            await ws.close()
            return ws

        app = web.Application()
        app.router.add_get("/json/version", version)
        app.router.add_get("/browser", browser)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        url = await relay.endpoint(lambda: f"http://127.0.0.1:{runner.addresses[0][1]}", TOKEN)
        async with aiohttp.ClientSession() as http:
            with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                await http.ws_connect(url)
            assert refused.value.status == 403
            async with http.ws_connect(url, headers=TOKEN, max_msg_size=0) as ws:
                await ws.send_json({"id": 1, "method": "Target.setAutoAttach", "params": {"autoAttach": True}})
                assert len((await ws.receive()).data) == len(BIG)
                await ws.send_json({"id": 2, "method": "Page.enable"})
                await ws.receive()
                assert (await ws.receive()).type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
        await runner.cleanup()
        assert got == [{"id": 1, "method": "Target.setDiscoverTargets", "params": {"discover": True}},
                       {"id": 2, "method": "Page.enable"}]

    asyncio.run(asyncio.wait_for(go(), 30))
