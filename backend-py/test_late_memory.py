"""Late memory never opens a second answer to an old message; a repeat in other words is not shown."""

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


def test_late_memory_goes_into_a_turn_still_answering():
    s = Session(answered=False)
    s._deliver_late_memory(Task(), "q")
    assert s.injected and not memory_advisor.take_kept("late")


def test_after_the_reply_or_with_a_newer_message_it_waits_for_the_next_one():
    for s in (Session(answered=True), Session(answered=False, held=["newer"])):
        s._deliver_late_memory(Task(), "q")
        assert not s.injected and "the late block" in memory_advisor.take_kept("late")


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
