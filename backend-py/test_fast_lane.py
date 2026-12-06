"""The fast lane (small_model_engine.try_fast_answer) has no tools: a reply with tool calls written as text is never an answer, and the
Ferret game constructor has no fast lane at all."""
import asyncio

import pytest

from app import small_model_engine as sme

# the two seen live (the constructor, 2026-11-23 and 2026-12-02), cut down
FAKED = [
    'Собираю игру под Windows.\n<function_calls>\n<invoke name="ue_build">\n</invoke>\n</function_calls>\nСборка запущена.',
    'Сделаю модель.\n<function_calls>\n<invoke name="gpu_blender">\n<parameter name="script">import bpy</parameter>\n</invoke>\n</function_calls>\nГотово.',
    '<tool_call>{"name": "email_send"}</tool_call> Sent.',
]


class FakeAI:
    def __init__(self, reply):
        self.reply, self.calls = reply, 0

    def resolve_agentic(self, *args, **kwargs):
        self.calls += 1
        return self.reply


def ask(monkeypatch, tmp_path, reply):
    ai = FakeAI(reply)

    async def model_ai():
        return ai

    monkeypatch.setattr(sme, "camerlengo_ai", object())
    monkeypatch.setattr(sme, "_model_ai", model_ai)
    monkeypatch.setattr(sme, "_fast_lane_messages", lambda *a, **k: [])
    return asyncio.run(sme.try_fast_answer(str(tmp_path), None, "do it", [], "English", False)), ai


@pytest.mark.parametrize("reply", FAKED)
def test_tool_calls_written_as_text_are_declined(monkeypatch, tmp_path, reply):
    monkeypatch.delenv("CAROLINE_FERRET_EDITOR", raising=False)
    result, ai = ask(monkeypatch, tmp_path, reply)
    assert result == (None, 1, None) and ai.calls == 1


def test_a_plain_answer_still_goes_out(monkeypatch, tmp_path):
    monkeypatch.delenv("CAROLINE_FERRET_EDITOR", raising=False)
    result, _ = ask(monkeypatch, tmp_path, "Plants turn light into sugar; to invoke a metaphor, they cook with it.")
    assert result[0] and result[0].startswith("Plants")


def test_no_fast_lane_in_the_constructor(monkeypatch, tmp_path):
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", "1")
    result, ai = ask(monkeypatch, tmp_path, "Done.")
    assert result == (None, None, None) and ai.calls == 0
