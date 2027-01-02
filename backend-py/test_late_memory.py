"""The turn waits for the memory search, with a remark that it runs; a repeat in other words is not shown."""

import asyncio

from app import dialogue_log, memory_advisor
from app.chat_session_mixins.delivery_report import DeliveryReportMixin
from app.chat_session_mixins.engine_lifecycle import EngineLifecycleMixin
from app.microagents import reply_repeat_check


class Task:
    def cancelled(self):
        return False

    def exception(self):
        return None

    def result(self):
        return "the late block"


class Session(EngineLifecycleMixin):
    tab_id = "late"
    ended = False
    turn_pending = True
    last_real_user_question = "q"

    def __init__(self, answered, held=()):
        self.real_user_turn_answered = answered
        self._held_user_messages = list(held)
        self._pending_tool_calls = {}
        self.injected = []

    def inject_own_note(self, text, *a, **k):   # her own notes (2026-12-29): the same, without the guard
        return self.inject_proactive(text)

    def inject_proactive(self, text):
        self.injected.append(text)


def test_the_turn_says_the_search_runs_then_waits_and_goes_on_with_what_was_found(monkeypatch):
    """Owner, 2026-12-29: start the turn with "the search is on", then go on with what it found -- no late delivery."""
    from app.chat_session_mixins import engine_lifecycle

    shown = []

    async def lookup(message, dialogue, tab_id, on_search=None):
        on_search()
        on_search()                       # said once only
        await asyncio.sleep(0.05)
        assert shown == [engine_lifecycle.MEMORY_SEARCH_REMARK]   # the remark is out before the search ends
        return "THE BLOCK"

    async def note(text):
        shown.append(text)

    monkeypatch.setattr(memory_advisor, "memory_block", lookup)
    monkeypatch.setattr(engine_lifecycle, "_read_recent_dialogue_lines", lambda *a: [])
    monkeypatch.setattr("app.recipes.block", lambda *a: "")
    s = Session(answered=False)
    s.last_saved_session_id, s.workspace_dir = None, "."
    s._send_ladder_note = note
    s._queue_split_parts = lambda *a: None
    item = {"memory_advice_for": "what did I say?", "message": {"message": {"content": [{"type": "text", "text": "q"}]}}}
    asyncio.run(s._glue_memory_advice(item))
    assert shown == [engine_lifecycle.MEMORY_SEARCH_REMARK]
    assert "THE BLOCK" in item["message"]["message"]["content"][-1]["text"] and not s.injected


def test_a_repeat_is_judged_against_what_was_just_shown(tmp_path, monkeypatch):
    seen = []

    async def judge(earlier, new):
        seen.append((earlier, new))
        return True

    monkeypatch.setattr(reply_repeat_check, "says_nothing_new", judge)

    class S(DeliveryReportMixin):
        workspace_dir = str(tmp_path)
        tab_id = "1"
        headless = False

    assert not asyncio.run(S()._says_nothing_new("again")) and not seen    # nothing was shown lately
    dialogue_log.append(str(tmp_path), "1", dialogue_log.ASSISTANT, "Understood.")
    assert asyncio.run(S()._says_nothing_new("Remembered.")) and seen == [("Understood.", "Remembered.")]
