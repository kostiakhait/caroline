"""search.plan steers a web search by the task (owner's order 2026-12-29). Run: python -m pytest test_search_plan.py -q"""
import asyncio
import threading

from app import small_model_engine as e
from app.microagents import search_plan as sp
from app.plugins import voice_api


def _loop_in_thread():
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    return loop


def _run_search(monkeypatch, agent_reply, task="", voice=False):
    seen = {}

    async def fake_agent(name, module, agent_input):
        seen["agent"] = (name, agent_input)
        return agent_reply

    def fake_once(question, ai, cfg, results=e.WEB_SEARCH_MAX_RESULTS, timeout_s=e.WEB_SEARCH_TIMEOUT_S):
        seen["search"] = (results, timeout_s)
        return "answer", [{"url": "https://example.org", "title": "Page", "content": "x" * 5000}]

    monkeypatch.setattr(voice_api, "_run_local_microagent", fake_agent)
    monkeypatch.setattr(e, "_web_search_once", fake_once)
    tracker = e._TurnTracker()
    tracker.task_text, tracker.is_voice = task, voice
    loop = _loop_in_thread()
    try:
        text = e._run_web_search_tool("web_search", {"question": "q"}, None, None, tracker, loop)
    finally:
        loop.call_soon_threadsafe(loop.stop)
    return text, seen


def test_the_plan_decides_pages_excerpts_and_time(monkeypatch):
    text, seen = _run_search(monkeypatch, {"status": "ok", "output": {"results": 12, "excerpt_chars": 1500, "timeout_s": 90}},
                             task="Подготовь письмо в банк о переводе", voice=False)
    assert seen["agent"][0] == sp.SEARCH_PLAN
    assert seen["agent"][1] == {"question": "q", "task": "Подготовь письмо в банк о переводе", "voice": False}
    assert seen["search"] == (12, 90.0)
    assert "x" * 1500 in text and "x" * 1501 not in text


def test_without_the_plan_the_search_runs_on_the_fallback(monkeypatch):
    text, seen = _run_search(monkeypatch, {"status": "error", "error": "down"}, voice=True)
    assert seen["agent"][1]["voice"] is True
    assert seen["search"] == (e.WEB_SEARCH_MAX_RESULTS, e.WEB_SEARCH_TIMEOUT_S)
    assert "x" * e.WEB_SEARCH_EXCERPT_CHARS in text


def test_verify():
    ok = {"results": 3, "excerpt_chars": 400, "timeout_s": 20}
    assert sp.verify_search_plan({}, ok) is None
    assert sp.verify_search_plan({}, {**ok, "results": 0})
    assert sp.verify_search_plan({}, {**ok, "results": True})
    assert sp.verify_search_plan({}, {**ok, "excerpt_chars": 50})
    assert sp.verify_search_plan({}, {**ok, "timeout_s": 2})
    assert "Spoken conversation: yes" in sp.prompt_search_plan({"question": "q", "voice": True}, None)


def test_a_web_search_result_stays_whole_in_the_trace():
    long = "y" * (e.TRACE_RESULT_CHARS * 3)
    assert long in e._trace_line("web_search", "{}", long)
    assert long not in e._trace_line("email_list", "{}", long)
