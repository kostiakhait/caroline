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
