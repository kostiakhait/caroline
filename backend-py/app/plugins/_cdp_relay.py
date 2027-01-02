"""The way from Playwright to RoCat's DevTools port: everything passes as it is, except how new pages are met.

Playwright asks the browser to attach it to every new page by itself (Target.setAutoAttach; no option turns it off).
While anybody has asked for that, Chromium stops a page opened from another one until the driver lets it go, and with it
the whole renderer process: a page opened from her panel or from the mail page lives in their process, so they stood too
("Debugger paused in another tab") for as long as the driver was busy. waitForDebuggerOnStart=false alone does not help
(checked 2027-01-01: the opener stands all the same). So the relay asks the browser only to tell of its targets
(Target.setDiscoverTargets) and attaches Playwright to each one itself: it hears the same Target.attachedToTarget, and no
page is ever stopped. What Playwright loses: its settings reach a new page just after its start, not before it, the same
as with the tabs that were open before it attached.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from typing import Any, Callable

_sites: dict[Any, str] = {}   # event loop -> the relay's address in it
_ATTACHED_TYPES = ("page", "background_page", "service_worker")   # what Playwright keeps; it lets go of the rest
_DISCOVERY = ("Target.targetCreated", "Target.targetInfoChanged", "Target.targetDestroyed", "Target.targetCrashed")
_OF_A_SESSION = re.compile(r'"sessionId":"\w+"\}$')   # the browser writes the session last: a page's message, not its own
_FIRST_ID = 1_000_000_000   # the relay's own commands: far above the driver's numbers


class Meeting:
    """One connection's rules: what goes to the browser for a command of the driver, and what comes back."""

    def __init__(self) -> None:
        self._ids = itertools.count(_FIRST_ID)
        self._met: set[str] = set()       # targets attached to, or being attached to
        self._pending: set[int] = set()   # attaches not answered yet
        self._held: list[str] = []        # the browser's own answers that wait for them

    def to_browser(self, text: str) -> str:
        if '"Target.setAutoAttach"' not in text:
            return text
        message = json.loads(text)
        if message.get("method") != "Target.setAutoAttach" or not message["params"].get("autoAttach"):
            return text
        if "sessionId" in message:   # a page's own frames and workers
            message["params"]["waitForDebuggerOnStart"] = False
        else:
            message.update(method="Target.setDiscoverTargets", params={"discover": True})
        return json.dumps(message)

    def from_browser(self, text: str) -> tuple[list[str], list[str]]:
        """-> (for the driver, for the browser)."""
        if _OF_A_SESSION.search(text[-80:]):
            return [text], []
        message = json.loads(text)
        if message.get("method") in _DISCOVERY:
            info = message["params"].get("targetInfo", {})   # a new tab may be called "other" first and "page" a moment later
            if info.get("type") not in _ATTACHED_TYPES or info["targetId"] in self._met:
                return [], []
            self._met.add(info["targetId"])
            number = next(self._ids)
            self._pending.add(number)
            return [], [json.dumps({"id": number, "method": "Target.attachToTarget",
                                    "params": {"targetId": info["targetId"], "flatten": True}})]
        if "id" not in message:
            return [text], []
        # Playwright counts on a page being attached before the answer to what made it (Target.createTarget, the attach).
        if message["id"] in self._pending:   # an error too: the target is gone already
            self._pending.discard(message["id"])
        else:
            self._held.append(text)
        if self._pending:
            return [], []
        held, self._held = self._held, []
        return held, []


async def endpoint(devtools_url: Callable[[], str], headers: dict[str, str]) -> str:
    """The address for connect_over_cdp, on loopback; it wants the same `headers` (the token) as the browser's own port.
    `devtools_url` is asked at every connection: a restarted browser may be at another address."""
    loop = asyncio.get_running_loop()
    if loop in _sites:
        return _sites[loop]
    import aiohttp  # noqa: PLC0415
    from aiohttp import web  # noqa: PLC0415

    async def relay(request: web.Request) -> web.StreamResponse:
        if any(request.headers.get(name) != value for name, value in headers.items()):
            raise web.HTTPForbidden
        async with aiohttp.ClientSession(headers=headers) as http:
            async with http.get(f"{devtools_url()}/json/version") as resp:
                url = (await resp.json())["webSocketDebuggerUrl"]
            async with http.ws_connect(url, max_msg_size=0) as browser:
                meeting = Meeting()
                driver = web.WebSocketResponse(max_msg_size=0, compress=False)
                await driver.prepare(request)

                async def to_browser() -> None:
                    async for message in driver:
                        if message.type is aiohttp.WSMsgType.TEXT:
                            await browser.send_str(meeting.to_browser(message.data))

                async def to_driver() -> None:
                    async for message in browser:
                        if message.type is aiohttp.WSMsgType.TEXT:
                            for_driver, for_browser = meeting.from_browser(message.data)
                            for text in for_browser:
                                await browser.send_str(text)
                            for text in for_driver:
                                await driver.send_str(text)

                ways = [asyncio.ensure_future(to_browser()), asyncio.ensure_future(to_driver())]
                try:
                    await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
                finally:   # one side is gone: the other is closed too, so Playwright sees a closed browser as closed
                    for way in ways:
                        way.cancel()
                    await asyncio.gather(*ways, return_exceptions=True)
                    await driver.close()
                return driver

    app = web.Application()
    app.router.add_get("/", relay)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    _sites[loop] = f"ws://127.0.0.1:{runner.addresses[0][1]}/"
    return _sites[loop]
