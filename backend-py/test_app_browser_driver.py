"""Owner 2026-12-31: Playwright's driver died while she opened her WhatsApp, and every later call failed with "Connection
closed while reading from the driver" until RoCat was restarted. A dead driver is replaced, and nothing of it is kept."""
import asyncio
from types import SimpleNamespace

import pytest

ab = pytest.importorskip("app.plugins._chromium_app_browser")


class _Failed:
    """The transport's on_error_future after the driver's pipe ended."""

    def __init__(self, dead: bool):
        self.dead = dead

    def done(self) -> bool:
        return self.dead


def _pw(dead: bool):
    # 2027-01-01 live: a driver that dies leaves _closed_error empty (only a deliberate stop sets it); the sign is
    # the transport's on_error_future, done with "Connection closed while reading from the driver".
    return SimpleNamespace(_impl_obj=SimpleNamespace(_connection=SimpleNamespace(
        _closed_error=None, _transport=SimpleNamespace(on_error_future=_Failed(dead)))))


def test_a_driver_whose_pipe_ended_is_dead():
    assert ab._driver_dead(_pw(True)) and not ab._driver_dead(_pw(False))


def test_a_dead_driver_is_replaced_and_its_windows_forgotten(monkeypatch):
    fresh = _pw(False)

    class Starter:
        async def start(self):
            return fresh

    monkeypatch.setattr(ab, "async_playwright", lambda: Starter())
    # The real rocat.forget(): 2027-01-01 a second, async forget(context, url) shadowed it, and the replacement
    # would have failed with a TypeError.
    monkeypatch.setattr(ab.rocat, "_browser", object())
    monkeypatch.setattr(ab, "_playwright_instance", _pw(True))
    monkeypatch.setitem(ab._windows, "whatsapp_self", object())
    monkeypatch.setitem(ab.cdp._cache, -1, object())

    assert asyncio.run(ab._get_playwright()) is fresh
    assert not ab._windows and -1 not in ab.cdp._cache and ab.rocat._browser is None


def test_a_live_driver_is_kept(monkeypatch):
    live = _pw(False)
    monkeypatch.setattr(ab, "_playwright_instance", live)
    monkeypatch.setattr(ab, "async_playwright", lambda: pytest.fail("a live driver was started again"))
    assert asyncio.run(ab._get_playwright()) is live
