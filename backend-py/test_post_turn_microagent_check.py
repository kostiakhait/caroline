"""The post-turn completion check is decided by the microagent only (chat_session_mixins/watchdog.py).
Run: python -m pytest test_post_turn_microagent_check.py -q"""

import asyncio
from types import SimpleNamespace

from app import small_model_engine as sme
from app.chat_session_mixins.watchdog import WatchdogMixin


class Tab(WatchdogMixin):
    def __init__(self):
        self.tab_id, self.workspace_dir, self.ended = "t", "ws", False
        self._post_turn_checks_halted = False
        self._awaiting_post_turn_check_reply = False
        self._held_user_messages, self.last_real_user_question = [], "task"
        self.injected = []

    def inject_own_note(self, text, *a, **k):   # her own notes (2026-12-29): the same, without the guard
        return self.inject_proactive(text)

    def inject_proactive(self, text, *a, **k):
        self.injected.append(text)
        return True

    def _ladder_recent_dialogue(self):
        return ""

    def _recent_repeat_of(self, text):
        return False

    def _owe_content(self):
        pass


def verdict(monkeypatch, answer):
    async def fake(*args, **kw):
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def fake_certain(*args, **kw):
        got = await fake(*args, **kw)
        return got if len(got) == 3 else (*got, False)

    monkeypatch.setattr(sme, "verify_claude_attempt", fake)
    monkeypatch.setattr(sme, "verify_claude_attempt_certain", fake_certain)


def run(tab):
    asyncio.run(tab._post_turn_microagent_verdict("NUDGE", "task", "reply", ["- Bash -> ok"]))


def test_a_verdict_overtaken_by_a_new_message_is_dropped(monkeypatch):
    tab = Tab()
    verdict(monkeypatch, ("up", "not done"))
    tab.last_real_user_question = "a newer request"
    run(tab)
    assert tab.injected == []


def test_finished_work_sends_nothing_to_the_model(monkeypatch):
    tab = Tab()
    verdict(monkeypatch, ("done", ""))
    run(tab)
    assert tab.injected == [] and not tab._awaiting_post_turn_check_reply


def test_unfinished_work_reaches_the_model_with_the_reason(monkeypatch):
    tab = Tab()
    verdict(monkeypatch, ("up", "the second letter was not sent"))
    run(tab)
    assert len(tab.injected) == 1 and tab.injected[0].startswith("NUDGE") and "second letter" in tab.injected[0]
    assert tab._awaiting_post_turn_check_reply


def test_a_failing_microagent_sends_nothing(monkeypatch):
    tab = Tab()
    verdict(monkeypatch, RuntimeError("down"))
    run(tab)
    assert tab.injected == []


def _fire(tab, monkeypatch):
    seen = {}

    async def fake_verdict(nudge, task, reply, trace):
        seen["trace"] = trace

    monkeypatch.setattr(tab, "_post_turn_microagent_verdict", fake_verdict, raising=False)
    tab._post_turn_check_rounds = 0
    tab.last_real_user_question = "task"
    tab._turn_last_visible_text = "reply"
    tab.turn_tool_outcomes = {"Bash": SimpleNamespace(name="Bash", is_error=False, result_preview="")}
    tab._turn_outcomes_summary = lambda: ""

    async def go():
        tab._fire_post_turn_completion_check()
        await asyncio.sleep(0)

    asyncio.run(go())
    return seen["trace"]


def test_a_turn_without_its_own_tool_calls_is_checked_with_an_empty_trace(monkeypatch):
    tab = Tab()
    tab._turn_tool_call_count = 0
    assert _fire(tab, monkeypatch) == []


def test_a_turn_with_tool_calls_keeps_the_trace(monkeypatch):
    tab = Tab()
    tab._turn_tool_call_count = 2
    assert _fire(tab, monkeypatch) == ["- Bash -> ok"]


def test_announced_next_steps_are_unfinished_work_for_the_verifier():
    prompt = sme._build_verification_prompt(
        sme._TurnTracker(), "Готово. Дальше проставлю дату.", True, [], False, False, "", claude_attempt=True,
        recent_dialogue="x",
    )
    assert "NOT finished" in prompt and "next I will" in prompt


def test_a_reply_that_only_repeats_what_was_just_shown_is_not_checked_again(monkeypatch):
    """2026-12-18: the check's own continuation restated "the form opened"; the checker took its empty trace for "claimed
    without doing" and asked again, round after round."""
    tab = Tab()
    asked = []

    async def fake_verdict(*args):
        asked.append(args)

    monkeypatch.setattr(tab, "_post_turn_microagent_verdict", fake_verdict, raising=False)
    tab._post_turn_check_rounds = 0
    tab._turn_last_visible_text = "The form opened in the built-in browser."
    tab.turn_tool_outcomes, tab._turn_tool_call_count = {}, 0
    tab._turn_outcomes_summary = lambda: ""
    tab._recent_repeat_of = lambda text: True

    async def go():
        tab._fire_post_turn_completion_check()
        await asyncio.sleep(0)

    asyncio.run(go())
    assert asked == []
    tab._recent_repeat_of = lambda text: False
    tab._post_turn_check_rounds = 0
    asyncio.run(go())
    assert len(asked) == 1


def _closing(monkeypatch, tab):
    closed = []

    async def close():
        closed.append(tab.tab_id)

    monkeypatch.setattr(tab, "_close_task_tabs", close)
    return closed


def test_work_the_checker_calls_finished_closes_the_task_tabs(monkeypatch):
    tab = Tab()
    closed = _closing(monkeypatch, tab)
    verdict(monkeypatch, ("done", "", True))

    async def go():
        await tab._post_turn_microagent_verdict("NUDGE", "task", "reply", ["- Bash -> ok"])
        await asyncio.sleep(0)
    asyncio.run(go())
    assert closed == ["t"] and tab.injected == []


def test_a_done_without_the_checker_saying_so_keeps_the_tabs(monkeypatch):
    tab = Tab()
    closed = _closing(monkeypatch, tab)
    verdict(monkeypatch, ("done", "", False))

    async def go():
        await tab._post_turn_microagent_verdict("NUDGE", "task", "reply", ["- Bash -> ok"])
        await asyncio.sleep(0)
    asyncio.run(go())
    assert closed == []


def test_unfinished_work_keeps_the_tabs(monkeypatch):
    tab = Tab()
    closed = _closing(monkeypatch, tab)
    verdict(monkeypatch, ("up", "not done", False))

    async def go():
        await tab._post_turn_microagent_verdict("NUDGE", "task", "reply", ["- Bash -> ok"])
        await asyncio.sleep(0)
    asyncio.run(go())
    assert closed == [] and tab.injected


# --- whoever waits for the work's end (her reminder's own session) is told when the check pushes no more (2026-12-27) ---

def settled_after(monkeypatch, answer):
    tab = Tab()
    calls = []
    tab._post_turn_verdict_pending = True
    tab.on_post_turn_settled = lambda: calls.append(True)
    verdict(monkeypatch, answer)
    run(tab)
    return tab, calls


def test_finished_work_tells_the_waiting_session(monkeypatch):
    tab, calls = settled_after(monkeypatch, ("done", ""))
    assert calls == [True] and not tab._post_turn_verdict_pending and tab.on_post_turn_settled is None


def test_a_failed_check_tells_the_waiting_session_too(monkeypatch):
    tab, calls = settled_after(monkeypatch, RuntimeError("down"))
    assert calls == [True] and not tab._post_turn_verdict_pending


def test_unfinished_work_keeps_the_session_waiting_for_the_next_round(monkeypatch):
    tab, calls = settled_after(monkeypatch, ("up", "the AAB was not uploaded"))
    assert calls == [] and len(tab.injected) == 1 and not tab._post_turn_verdict_pending
