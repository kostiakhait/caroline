"""Her labelled windows as tabs of the RoCat that hosts her, instead of separate Chromium processes.

RoCat opens its DevTools port on loopback and hands her the port and its token (CAROLINE_ROCAT_CDP_PORT/_TOKEN).
The tabs live in the person's own profile (the sign-ins are shared, PLAN-NEXT section 3) and are opened behind the
tab the person is looking at. A label remembers its tab (rocat_tabs.json in her workspace).

A tab that is not in front is not drawn, and then clicks, scrolling, screenshots and the file chooser hang. Two
DevTools settings keep hers drawn: a screencast (acknowledged slowly, so it costs little) and focus emulation --
a page of the headless browser she used before was "visible" all the time in the same way. They do not help while
the RoCat window itself is minimized.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import time
import urllib.parse
import weakref
from pathlib import Path
from typing import Any

from playwright.async_api import Page

from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR

_TABS_FILE = Path(WORKSPACE_DIR) / "rocat_tabs.json"
ACK_DELAY_S = 2.0   # one acknowledged frame in this time: the tab stays drawn, the capture costs little
_keys = itertools.count(1)
_lock = asyncio.Lock()
_browser: Any = None
_browser_session: Any = None
_awake: dict[Any, Any] = {}   # page -> its DevTools session
_hers: "weakref.WeakSet[Any]" = weakref.WeakSet()   # the tabs she opened for her labels; the rest are the person's


def active() -> bool:
    return bool(os.environ.get("CAROLINE_ROCAT_CDP_PORT") and os.environ.get("CAROLINE_ROCAT_CDP_TOKEN"))


def next_key() -> int:
    """A stand-in for a window's own CDP port: negative, so it is never mistaken for one."""
    return -next(_keys)


def remembered() -> dict[str, Any]:
    try:
        data = json.loads(_TABS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(label: str, entry: dict[str, str] | None) -> None:
    data = remembered()
    if entry is None:
        data.pop(label, None)
    else:
        data[label] = entry
    _TABS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _TABS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(_TABS_FILE)


FAIL_MEMORY_S = 10.0   # a connect that failed is not tried again at once: the same wait of 15 s again and again helps nobody
CONNECT_TIMEOUT_MS = 45000   # right after RoCat starts its restored tabs are still loading and answer slowly
_failed: tuple[float, str] | None = None


async def _hung_tabs() -> list[str]:
    """Titles of the tabs that do not answer DevTools at all (a hung renderer): Playwright waits for every tab it meets."""
    import aiohttp  # noqa: PLC0415 -- only on the failure path

    port, headers = os.environ["CAROLINE_ROCAT_CDP_PORT"], {"x-rocat-token": os.environ["CAROLINE_ROCAT_CDP_TOKEN"]}
    out: list[str] = []
    try:
        async with aiohttp.ClientSession(headers=headers) as http:
            async with http.get(f"http://127.0.0.1:{port}/json/list", timeout=aiohttp.ClientTimeout(total=5)) as resp:
                targets = await resp.json()

            async def alive(target: dict[str, Any]) -> None:
                try:
                    async with http.ws_connect(target["webSocketDebuggerUrl"], timeout=3) as ws:
                        await ws.send_json({"id": 1, "method": "Runtime.evaluate", "params": {"expression": "1"}})
                        await asyncio.wait_for(ws.receive(), 3)
                except Exception:  # noqa: BLE001 -- no answer
                    out.append(f"{target.get('title') or target.get('url')} ({target.get('url', '')[:80]})")

            await asyncio.gather(*(alive(t) for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")))
    except Exception:  # noqa: BLE001 -- the list itself is not there: nothing more to say
        pass
    return out


async def browser(playwright: Any) -> Any:
    global _browser, _browser_session, _failed
    async with _lock:
        if _browser is None or not _browser.is_connected():
            if _failed and time.monotonic() - _failed[0] < FAIL_MEMORY_S:
                raise RuntimeError(_failed[1])
            # no_defaults: nothing of Playwright's (downloads, emulation) is put on the person's own tabs.
            try:
                _browser = await playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{os.environ['CAROLINE_ROCAT_CDP_PORT']}",
                    headers={"x-rocat-token": os.environ["CAROLINE_ROCAT_CDP_TOKEN"]}, no_defaults=True, timeout=CONNECT_TIMEOUT_MS)
            except Exception as exc:
                hung = await _hung_tabs()
                why = ("RoCat is busy: these tabs did not answer in time (still loading or hung), so I cannot attach to the browser yet: "
                       + "; ".join(hung)) if hung else f"RoCat did not let me attach: {exc}"
                _failed = (time.monotonic(), why)
                log_event("plugin:appbrowser", "rocat_attach_failed", hung=hung)
                raise RuntimeError(why) from exc
            _failed = None
            _browser_session = await _browser.new_browser_cdp_session()
            _awake.clear()
            for context in _browser.contexts:
                for page in context.pages:
                    _leave_dialogs_to_the_person(page)
                context.on("page", _leave_dialogs_to_the_person)
        return _browser


def _leave_dialogs_to_the_person(page: Page) -> None:
    """Attached over DevTools she is told of every alert / confirm / prompt of every tab, and Playwright dismisses those
    nobody listens to: on the person's own tabs a confirm() then answered "no" before it was seen (the mail page's
    "Delete for good?" did nothing). With a listener here a dialog of the person's tab stays on the screen for the person
    to answer; one of her own tabs is dismissed as before, so no step of hers waits on a dialog nobody sees."""
    async def on_dialog(dialog: Any) -> None:
        if page in _hers:
            try:
                await dialog.dismiss()
            except Exception:  # noqa: BLE001 -- answered or gone meanwhile
                pass

    page.on("dialog", lambda dialog: asyncio.ensure_future(on_dialog(dialog)))


async def target_id(page: Page) -> str:
    session = await page.context.new_cdp_session(page)
    try:
        return (await session.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
    finally:
        await session.detach()


async def _page_of(context: Any, wanted: str) -> Page | None:
    for page in list(context.pages):
        try:
            if not page.is_closed() and await target_id(page) == wanted:
                return page
        except Exception:  # noqa: BLE001 -- a tab the person is closing right now
            continue
    return None


async def keep_drawn(page: Page) -> None:
    if page in _awake:
        return
    session = await page.context.new_cdp_session(page)

    async def ack(event: dict[str, Any]) -> None:
        await asyncio.sleep(ACK_DELAY_S)
        try:
            await session.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
        except Exception:  # noqa: BLE001 -- the tab is gone
            pass

    session.on("Page.screencastFrame", lambda event: asyncio.ensure_future(ack(event)))
    await session.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
    await session.send("Page.startScreencast", {"format": "jpeg", "quality": 1, "maxWidth": 64, "maxHeight": 64})
    _awake[page] = session
    page.once("close", lambda _page: _awake.pop(page, None))


async def open_tab(playwright: Any, label: str, url: str | None) -> Page:
    """The label's tab: the one it had, one already showing its address, or a new one behind the person's tab."""
    connected = await browser(playwright)
    context = connected.contexts[0]
    entry = remembered().get(label) or {}
    page = await _page_of(context, entry.get("target", "")) if entry.get("target") else None
    if page is None and entry.get("url", "").startswith(("http://", "https://")):
        # RoCat was restarted and restored its tabs: theirs are new targets with the old addresses.
        page = next((p for p in context.pages if not p.is_closed() and p.url == entry["url"]), None)
    if page is None:
        wanted = url or entry.get("url") or "about:blank"
        created = (await _browser_session.send("Target.createTarget", {"url": wanted, "background": True}))["targetId"]
        for _ in range(100):
            page = await _page_of(context, created)
            if page is not None:
                break
            await asyncio.sleep(0.1)
        if page is None:
            raise RuntimeError(f"RoCat opened no tab for {label}")
    elif url:
        await page.goto(url)
    _hers.add(page)
    await keep_drawn(page)
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:  # noqa: BLE001 -- a slow site: the tab is there all the same
        pass
    await note(label, page)
    log_event("plugin:appbrowser", "rocat_tab", label=label)
    return page


async def note(label: str, page: Page) -> None:
    _remember(label, {"target": await target_id(page), "url": page.url})


async def show(page: Page) -> None:
    """Bring the tab to the person: in front of its window, the window out of the tray or the taskbar."""
    window_id = (await _browser_session.send("Browser.getWindowForTarget", {"targetId": await target_id(page)}))["windowId"]
    bounds = (await _browser_session.send("Browser.getWindowBounds", {"windowId": window_id}))["bounds"]
    if bounds.get("windowState") == "minimized":
        await _browser_session.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}})
    await page.bring_to_front()


async def in_front(page: Page) -> bool:
    """The tab is the one its window shows and the window is not minimized or wholly covered."""
    session = _awake.get(page)
    if session is None:
        return await page.evaluate("document.visibilityState") == "visible"
    # With the screencast and the emulation on, every tab of hers calls itself visible: both are lifted to ask.
    await session.send("Page.stopScreencast")
    await session.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
    try:
        await asyncio.sleep(0.3)
        return await page.evaluate("document.visibilityState") == "visible"
    finally:
        _awake.pop(page, None)
        await session.detach()
        await keep_drawn(page)


async def close(label: str, page: Page) -> None:
    _awake.pop(page, None)
    _remember(label, None)
    if not page.is_closed():
        await page.close()


async def screenshot(page: Page, clip: dict[str, int] | None, max_width: int | None) -> str:
    """A tab has no viewport of Playwright's to shrink: the capture itself is scaled."""
    if clip is None:
        width, height, x, y = await page.evaluate("[innerWidth, innerHeight, scrollX, scrollY]")
    else:
        width, height = clip["width"], clip["height"]
        x, y = (await page.evaluate("[scrollX, scrollY]"))
        x, y = x + clip["x"], y + clip["y"]
    scale = max_width / width if clip is None and max_width and width > max_width else 1
    session = await page.context.new_cdp_session(page)
    try:
        ratio = await page.evaluate("devicePixelRatio")
        shot = await asyncio.wait_for(session.send("Page.captureScreenshot", {
            "format": "png", "clip": {"x": x, "y": y, "width": width, "height": height, "scale": scale / ratio}}), 20)
    finally:
        await session.detach()
    return shot["data"]


async def download(page: Page, click: Any, folder: Path) -> tuple[Path, str]:
    """Click and wait for the file in a folder of its own. -> (the file, the name the site gave it)."""
    session = await page.context.new_cdp_session(page)
    done: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    names: list[str] = []
    session.on("Page.downloadWillBegin", lambda e: names.append(e.get("suggestedFilename") or "download"))
    session.on("Page.downloadProgress",
               lambda e: e["state"] != "inProgress" and not done.done() and done.set_result(e["state"]))
    try:
        await session.send("Page.enable")
        await session.send("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(folder)})
        await click()
        state = await asyncio.wait_for(done, 120)
    finally:
        try:
            await session.send("Page.setDownloadBehavior", {"behavior": "default"})
            await session.detach()
        except Exception:  # noqa: BLE001
            pass
    files = [f for f in folder.iterdir() if f.is_file()]
    if state != "completed" or not files:
        raise RuntimeError(f"the download ended as {state}")
    return files[0], names[0] if names else files[0].name


async def forget(context: Any, url: str) -> None:
    """Sign the label's site out: its cookies and stored data leave the profile."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return
    for domain in {cookie["domain"] for cookie in await context.cookies([url])}:
        await context.clear_cookies(domain=domain)
    page = await context.new_page() if not context.pages else context.pages[0]
    session = await context.new_cdp_session(page)
    try:
        await session.send("Storage.clearDataForOrigin", {"origin": f"{parts.scheme}://{parts.netloc}", "storageTypes": "all"})
    finally:
        await session.detach()
