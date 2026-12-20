"""Hosted by RoCat, a labelled window is a tab of the host's browser (plugins/_rocat_tabs.py). The host is stood in
for by the bundled Chromium with a DevTools port. Run: python -m pytest test_rocat_tabs.py -q"""

import asyncio
import socket
import subprocess

import pytest

from app.plugins import _chromium_app_browser as b
from app.plugins import _rocat_tabs as rocat
from app.plugins import app_browser_cdp as cdp
from app.web_browser import bundled_chromium_path

pytestmark = pytest.mark.skipif(bundled_chromium_path() is None, reason="the bundled Chromium is not in this tree")

PAGE = "data:text/html,<button onclick=\"this.textContent='done'\">go</button>"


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
        host.kill()
        host.wait(10)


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
        host.kill()
