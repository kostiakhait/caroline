"""Owner 2026-12-31: Playwright's driver died while she opened her WhatsApp, and every later call failed with "Connection
closed while reading from the driver" until RoCat was restarted. A dead driver is replaced, and nothing of it is kept."""
import asyncio
from types import SimpleNamespace

import pytest

ab = pytest.importorskip("app.plugins._chromium_app_browser")


def _pw(dead: bool):
    return SimpleNamespace(_impl_obj=SimpleNamespace(_connection=SimpleNamespace(_closed_error=Exception("gone") if dead else None)))


def test_a_dead_driver_is_replaced_and_its_windows_forgotten(monkeypatch):
    fresh = _pw(False)

    class Starter:
        async def start(self):
            return fresh

    forgotten = []
    monkeypatch.setattr(ab, "async_playwright", lambda: Starter())
    monkeypatch.setattr(ab.rocat, "forget", lambda: forgotten.append(True))
    monkeypatch.setattr(ab, "_playwright_instance", _pw(True))
    monkeypatch.setitem(ab._windows, "whatsapp_self", object())
    monkeypatch.setitem(ab.cdp._cache, -1, object())

    assert asyncio.run(ab._get_playwright()) is fresh
    assert not ab._windows and -1 not in ab.cdp._cache and forgotten


def test_a_live_driver_is_kept(monkeypatch):
    live = _pw(False)
    monkeypatch.setattr(ab, "_playwright_instance", live)
    monkeypatch.setattr(ab, "async_playwright", lambda: pytest.fail("a live driver was started again"))
    assert asyncio.run(ab._get_playwright()) is live
