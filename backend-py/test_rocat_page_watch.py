"""The watch over RoCat's own pages (_rocat_tabs.watch_own_pages, 2026-12-30): only her pages are looked at, a standing one is
resumed first, and one that stands again after a resume has its renderer crashed and is loaded again."""
import asyncio

import pytest

from app.plugins import _rocat_tabs as rt


@pytest.fixture
def browser(monkeypatch):
    state = {"standing": set(), "calls": [], "rounds": 0}
    pages = [{"id": "p", "url": "chrome://caroline/?port=1"}, {"id": "m", "url": "chrome://mail/"},
             {"id": "w", "url": "https://example.com/"}]

    async def page_targets(http):
        return pages

    async def runs(http, target):
        return target["id"] not in state["standing"]

    async def page_calls(http, target, calls, timeout):
        methods = [m for m, _ in calls]
        state["calls"].append((target["id"], methods))
        if "Debugger.resume" in methods and state.get("resume_helps"):
            state["standing"].discard(target["id"])
        if "Page.reload" in methods:
            state["standing"].discard(target["id"])
        return True

    async def sleep(s):
        state["rounds"] += 1
        if state["rounds"] > state.get("max_rounds", 1):
            raise asyncio.CancelledError

    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", "1")
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    monkeypatch.setattr(rt, "_page_targets", page_targets)
    monkeypatch.setattr(rt, "_runs", runs)
    monkeypatch.setattr(rt, "_page_calls", page_calls)
    monkeypatch.setattr(rt.asyncio, "sleep", sleep)
    monkeypatch.setattr(rt, "_resumed", set())
    return state


def run(state):
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(rt.watch_own_pages())


def test_pages_that_run_are_left_alone(browser):
    run(browser)
    assert browser["calls"] == []


def test_a_held_page_is_resumed(browser):
    browser["standing"] = {"p"}
    browser["resume_helps"] = True
    run(browser)
    assert [m for i, m in browser["calls"] if i == "p"][0][:3] == ["Debugger.enable", "Debugger.resume", "Runtime.runIfWaitingForDebugger"]
    assert not any("Page.crash" in m for _, m in browser["calls"])


def test_a_page_that_stands_after_resume_is_crashed_and_reloaded(browser):
    browser["standing"] = {"m"}
    browser["max_rounds"] = 2
    run(browser)
    methods = [m for i, m in browser["calls"] if i == "m"]
    assert ["Page.crash"] in methods and ["Page.reload"] in methods


def test_other_sites_are_never_touched(browser):
    browser["standing"] = {"w"}
    run(browser)
    assert all(i != "w" for i, _ in browser["calls"])
