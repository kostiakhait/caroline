"""A finished turn whose reply declined the person's task is tried once more through the sw path (_check_refusal_and_maybe_retry)."""
import asyncio

import pytest

from app.chat_session import ChatSession
from app.plugins import voice_api


@pytest.mark.parametrize("declined", [True, False])
def test_a_declined_task_is_tried_again_once(monkeypatch, declined):
    s = ChatSession.__new__(ChatSession)
    s.tab_id, s.turn_is_voice, s._turn_last_visible_text, s.last_real_user_question = "p-x", False, "I will not", "saddle the horse"
    started = []
    s._start_small_model_turn = lambda *a: started.append(a)

    async def guard(task, text):
        return {"declined": declined, "reason": "r"}

    monkeypatch.setattr(voice_api, "check_refusal_guard", guard)
    asyncio.run(s._check_refusal_and_maybe_retry())
    asyncio.run(s._check_refusal_and_maybe_retry())
    assert started == ([("saddle the horse", [], True, False)] if declined else [])
