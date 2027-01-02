"""Hosted by RoCat, a labelled window is a tab of the host's browser (plugins/_rocat_tabs.py). The host is stood in
for by the bundled Chromium with a DevTools port. Run: python -m pytest test_rocat_tabs.py -q"""

import asyncio
import json
import socket
import subprocess

import aiohttp
import pytest

from app.plugins import _chromium_app_browser as b
from app.plugins import _rocat_tabs as rocat
from app.plugins import app_browser_cdp as cdp
from app.web_browser import bundled_chromium_path

pytestmark = pytest.mark.skipif(bundled_chromium_path() is None, reason="the bundled Chromium is not in this tree")

PAGE = "data:text/html,<button onclick=\"this.textContent='done'\">go</button>"


def _stop(host: subprocess.Popen) -> None:
    """The stand-in browser and every process it started: a kill of its first process left its children holding the profile."""
    if host.poll() is None:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(host.pid)], capture_output=True)
    try:
        host.wait(10)
    except subprocess.TimeoutExpired:
        host.kill()

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_label_is_a_tab_behind_the_persons(tmp_path, monkeypatch):
    port = _free_port()
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", str(port))
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    monkeypatch.setattr(rocat, "_TABS_FILE", tmp_path / "rocat_tabs.json")
    host = subprocess.Popen([str(bundled_chromium_path()), "--headless=new", f"--remote-debugging-port={port}",
                             f"--user-data-dir={tmp_path / 'profile'}", "--no-first-run", "about:blank"])

    async def go():
        playwright = await b._get_playwright()
        for _ in range(60):
            try:
                connected = await rocat.browser(playwright)
                break
            except Exception:
                await asyncio.sleep(0.5)
        theirs = connected.contexts[0].pages[0]

        opened = await b.open_window("site", PAGE)
        assert opened["cdpPort"] < 0 and len(connected.contexts[0].pages) == 2
        key = await b.get_port("site")
        found = await cdp.find(key, "go")
        await cdp.click(key, found[0]["ref"])
        assert await cdp.evaluate(key, "() => document.querySelector('button').textContent") == "done"
        assert (await b.screenshot("site", None, None, None, None, 200))["imageBase64"]

        first = rocat.remembered()["site"]["target"]
        b._windows.clear()
        cdp._cache.clear()
        await b.open_window("site", None)
        assert rocat.remembered()["site"]["target"] == first     # the same tab, not one more
        assert b.has_profile("site") and [p["label"] for p in b.list_profiles()] == ["site"]

        await b.close_window("site")
        assert connected.contexts[0].pages == [theirs] and rocat.remembered() == {}
        await playwright.stop()

    try:
        asyncio.run(go())
    finally:
        b._windows.clear()
        cdp._cache.clear()
        b._playwright_instance = None
        _stop(host)


def test_a_dialog_of_the_persons_tab_is_left_to_the_person(tmp_path, monkeypatch):
    """Attached over DevTools, Playwright used to dismiss every confirm() of the person's tabs before it was seen."""
    port = _free_port()
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", str(port))
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    monkeypatch.setattr(rocat, "_TABS_FILE", tmp_path / "rocat_tabs.json")
    monkeypatch.setattr(rocat, "_browser", None)
    host = subprocess.Popen([str(bundled_chromium_path()), "--headless=new", f"--remote-debugging-port={port}",
                             f"--user-data-dir={tmp_path / 'profile'}", "--no-first-run", "about:blank"])

    async def go():
        playwright = await b._get_playwright()
        for _ in range(60):
            try:
                connected = await rocat.browser(playwright)
                break
            except Exception:
                await asyncio.sleep(0.5)
        theirs = connected.contexts[0].pages[0]
        # The person stands in for: a second DevTools client that answers the dialog after a while, as a person would.
        watcher = await connected.contexts[0].new_cdp_session(theirs)
        await watcher.send("Page.enable")
        seen = asyncio.get_running_loop().create_future()
        watcher.on("Page.javascriptDialogOpening", lambda e: seen.done() or seen.set_result(e["message"]))
        asked = asyncio.ensure_future(theirs.evaluate("confirm('Delete for good?')"))
        assert await asyncio.wait_for(seen, 10) == "Delete for good?"
        await asyncio.sleep(1.0)
        assert not asked.done()                     # nobody answered for the person
        await watcher.send("Page.handleJavaScriptDialog", {"accept": True})
        assert await asyncio.wait_for(asked, 10) is True

        hers = await connected.contexts[0].new_page()
        rocat._hers.add(hers)
        assert await asyncio.wait_for(hers.evaluate("confirm('x')"), 10) is False   # hers: dismissed, nothing waits
        await connected.close()

    try:
        asyncio.run(go())
    finally:
        _stop(host)


def test_her_tabs_are_reused_on_the_same_site_and_closed_at_the_task_end(tmp_path, monkeypatch):
    """A new label for a site she already has a tab of in this chat is that tab; the task's end closes the tabs the
    session worked in, but not one she showed to the person (owner, 2026-12-25)."""
    import http.server
    import threading

    from app.session_context import set_tab_id

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{web.server_address[1]}"
    other = f"http://localhost:{web.server_address[1]}"
    port = _free_port()
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", str(port))
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    monkeypatch.setattr(rocat, "_TABS_FILE", tmp_path / "rocat_tabs.json")
    monkeypatch.setattr(rocat, "_browser", None)
    monkeypatch.setattr(b, "_playwright_instance", None)   # an earlier test may have stopped its Playwright
    host = subprocess.Popen([str(bundled_chromium_path()), "--headless=new", f"--remote-debugging-port={port}",
                             f"--user-data-dir={tmp_path / 'profile'}", "--no-first-run", "about:blank"])

    async def go():
        playwright = await b._get_playwright()
        for _ in range(60):
            try:
                connected = await rocat.browser(playwright)
                break
            except Exception as exc:
                last = exc
                await asyncio.sleep(0.5)
        else:
            raise AssertionError(f"no browser to attach to: {last}")
        tabs = lambda: len(connected.contexts[0].pages)  # noqa: E731 -- a fresh count each time
        set_tab_id("2")
        await b.open_window("console-1", site + "/")
        await b.open_window("console-2", site + "/?again")           # a new name, the same site: no new tab
        assert tabs() == 2
        assert rocat.remembered()["console-1"]["target"] == rocat.remembered()["console-2"]["target"]
        await b.open_window("elsewhere", other + "/")                 # another site: its own tab
        assert tabs() == 3

        set_tab_id("3")                                               # another chat keeps its own tabs
        await b.open_window("mine-3", site + "/")
        assert tabs() == 4

        assert sorted(await b.close_task_tabs("2")) == ["console-1", "console-2", "elsewhere"]
        assert tabs() == 2 and list(rocat.remembered()) == ["mine-3"]

        await b.open_window("shown", other + "/", on_screen=True)    # put in front of the person: his now
        assert await b.close_task_tabs("3") == ["mine-3"]
        assert list(rocat.remembered()) == ["shown"] and tabs() == 2
        await playwright.stop()

    try:
        asyncio.run(go())
    finally:
        b._windows.clear()
        cdp._cache.clear()
        b._playwright_instance = None
        _stop(host)
        web.shutdown()


def test_a_minimized_window_is_told_refuses_a_screenshot_and_is_restored(tmp_path, monkeypatch):
    """The owner's order 2026-12-26: her tools tell the state of RoCat's windows and restore a minimized one, and a screenshot
    of a tab in a minimized window is refused until it is restored. A real window (off screen): a headless one never minimizes."""
    from app.plugins import rocat_tabs_plugin as tools

    port = _free_port()
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", str(port))
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    monkeypatch.setattr(rocat, "_TABS_FILE", tmp_path / "rocat_tabs.json")
    monkeypatch.setattr(rocat, "_browser", None)
    monkeypatch.setattr(b, "_playwright_instance", None)   # an earlier test may have stopped its Playwright
    host = subprocess.Popen([str(bundled_chromium_path()), f"--remote-debugging-port={port}", "--window-position=-3000,-3000",
                             "--window-size=800,600", f"--user-data-dir={tmp_path / 'profile'}", "--no-first-run",
                             "--no-default-browser-check", "about:blank"])

    async def state() -> dict:
        return json.loads((await tools.rocat_window_state({}, None))["text"])

    async def go():
        playwright = await b._get_playwright()
        for _ in range(60):
            try:
                await rocat.browser(playwright)
                break
            except Exception as exc:
                last = exc
                await asyncio.sleep(0.5)
        else:
            raise AssertionError(f"no browser to attach to: {last}")
        await b.open_window("site", PAGE)
        first = await state()
        assert not first["minimized"] and len(first["windows"]) == 1 and len(first["windows"][0]["tabs"]) == 2
        window_id = first["windows"][0]["window_id"]

        async with aiohttp.ClientSession(headers={"x-rocat-token": "t"}) as http:
            await rocat._browser_calls(http, [("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "minimized"}})])
        assert (await state())["minimized"]
        with pytest.raises(RuntimeError, match="rocat_window_restore"):
            await b.screenshot("site", None, None, None, None, 200)

        restored = json.loads((await tools.rocat_window_restore({}, None))["text"])
        assert restored["windows"][0]["state"] != "minimized" and not (await state())["minimized"]
        assert (await b.screenshot("site", None, None, None, None, 200))["imageBase64"]
        with pytest.raises(ValueError, match="no window"):
            await tools.rocat_window_restore({"window_id": window_id + 999}, None)
        await playwright.stop()

    try:
        asyncio.run(go())
    finally:
        b._windows.clear()
        cdp._cache.clear()
        b._playwright_instance = None
        _stop(host)


def test_the_window_of_her_own_account_is_on_the_screen_only_for_the_sign_in(tmp_path, monkeypatch):
    """Owner, 2027-01-02: a second RoCat window with her WhatsApp stood on his screen all the time."""
    port = _free_port()
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", str(port))
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    monkeypatch.setattr(rocat, "_TABS_FILE", tmp_path / "rocat_tabs.json")
    monkeypatch.setattr(rocat, "_browser", None)
    monkeypatch.setattr(rocat, "_profiles", {})
    monkeypatch.setattr(rocat, "_in_sight", set())
    host = subprocess.Popen([str(bundled_chromium_path()), "--headless=new", f"--remote-debugging-port={port}",
                             f"--user-data-dir={tmp_path / 'profile'}", "--no-first-run", "about:blank"])
    label = "whatsapp_self"

    async def go():
        playwright = await b._get_playwright()
        for _ in range(60):
            try:
                connected = await rocat.browser(playwright)
                break
            except Exception:
                await asyncio.sleep(0.5)
        theirs = await rocat.target_id(connected.contexts[0].pages[0])
        session = rocat._browser_session
        # RoCat's profile of the account is stood in for by a browser context of its own.
        profile = (await session.send("Target.createBrowserContext"))["browserContextId"]
        monkeypatch.setattr(rocat, "account_context", lambda name: profile if name == label else None)

        async def lefts() -> tuple[int, list[int]]:
            """(where the person's window stands, where hers do)"""
            his, hers = 0, []
            for window in await rocat.windows():
                if any(tab["id"] == theirs for tab in window["tabs"]):
                    his = window["left"]
                else:
                    hers.append(window["left"])
            return his, hers

        before = (await lefts())[0]
        away, shown = rocat.OUT_OF_SIGHT["left"], rocat.IN_SIGHT["left"]
        await b.open_window(label, PAGE, headless=False, on_screen=True)      # the sign-in
        assert await lefts() == (before, [shown])
        await rocat._accounts_out_of_sight()                                  # the watch leaves it to the person
        assert await lefts() == (before, [shown])
        await b.set_mode(label, True)                                         # signed in
        assert await lefts() == (before, [away])
        key = await b.get_port(label)
        found = await cdp.find(key, "go")
        await cdp.click(key, found[0]["ref"])
        assert await cdp.evaluate(key, "() => document.querySelector('button').textContent") == "done"
        assert (await b.screenshot(label, None, None, None, None, 200))["imageBase64"]

        # RoCat was started again: the window is restored on the screen, and the profile has another id than she remembers.
        await b.navigate(label, f"http://127.0.0.1:{port}/json/version")
        target = rocat.remembered()[label]["target"]
        rocat._remember(label, {**rocat.remembered()[label], "target": "gone", "context": "of the run before"})
        rocat._profiles.clear()
        b._windows.clear()
        b._modes.clear()
        window_id = (await session.send("Browser.getWindowForTarget", {"targetId": target}))["windowId"]
        await session.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"left": 80, "top": 60}})
        assert await lefts() == (before, [shown])
        await rocat._accounts_out_of_sight()
        assert await lefts() == (before, [away])
        await b.open_window(label, None)
        assert rocat.remembered()[label]["target"] == target                  # the restored tab, not one more
        assert await lefts() == (before, [away])

        await b.close_window(label)
        await b.open_window(label, PAGE, headless=True, on_screen=True)       # a new one is made away at once
        assert await lefts() == (before, [away])
        await b.open_window(label, None, headless=False, on_screen=True)      # asked to see it
        assert await lefts() == (before, [shown])
        await playwright.stop()

    try:
        asyncio.run(go())
    finally:
        b._windows.clear()
        b._modes.clear()
        cdp._cache.clear()
        b._playwright_instance = None
        _stop(host)
