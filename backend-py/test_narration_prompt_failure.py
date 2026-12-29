"""A failed model call is a failure, never a reply (2026-12-29): resolve_agentic gives "Agent error: ..." back as text,
and the result writer showed it in place of the answer it was asked to check.
Run: python -m pytest test_narration_prompt_failure.py -q"""

import asyncio

import pytest

from app import small_model_engine as sme
from app import sw_result_writer

_402 = "Agent error: SquirrelWisdom returned 402 Insufficient funds: the piastre balance is empty"
_ANSWER = ("I can't answer right now -- the balance has run out. "
           "Once it is topped up, everything will work as before.")


def _model_replying(monkeypatch, reply):
    class _AI:
        def resolve_agentic(self, *args, **kwargs):
            return reply

    async def model_ai():
        return _AI()

    monkeypatch.setattr(sme, "camerlengo_ai", object())
    monkeypatch.setattr(sme, "_model_ai", model_ai)


@pytest.mark.parametrize("reply", [_402, "Agent error: OpenRouter error HTTP 502: <html><title>502 Bad Gateway</title></html>",
                                   "Agent reached maximum iterations without completing."])
def test_a_failed_call_raises(monkeypatch, reply):
    _model_replying(monkeypatch, reply)
    with pytest.raises(RuntimeError):
        asyncio.run(sme.resolve_narration_prompt("prompt"))


@pytest.mark.parametrize("reply", ["OK", "", "Пишу: ошибка агента в отчёте пользователя найдена и исправлена."])
def test_a_reply_is_returned_as_it_is(monkeypatch, reply):
    _model_replying(monkeypatch, reply)
    assert asyncio.run(sme.resolve_narration_prompt("prompt")) == reply


def test_the_result_writer_keeps_the_answer_when_its_call_fails(monkeypatch):
    _model_replying(monkeypatch, _402)
    assert asyncio.run(sw_result_writer.write_result("back up the notes", _ANSWER)) == _ANSWER


def test_the_result_writer_still_rewrites(monkeypatch):
    _model_replying(monkeypatch, "The notes are backed up.")
    assert asyncio.run(sw_result_writer.write_result("back up the notes", '{"ok": true}')) == "The notes are backed up."
