"""An empty balance is told in words, never with the failure's own text (2027-01-02). Seen live every hour from 2026-12
to 2027-01: "I can't answer right now -- the balance has run out (SquirrelWisdom returned 402 Insufficient funds: ...)"
went to the chat, and the person read "Ошибка агента: SquirrelWisdom вернул 402". The reason stays in the log and on the
status bar. Run: python -m pytest test_funds_answer_plain.py -q"""

import asyncio
import re

from app import model_billing
from app import small_model_engine as e

_MACHINERY = re.compile(r"\b402\b|agent error|returned|insufficient funds|\(", re.IGNORECASE)


def test_the_answer_names_the_balance_without_the_error():
    text = e._funds_exhausted_final_answer(model_billing.INSUFFICIENT_FUNDS_TEXT)
    assert not _MACHINERY.search(text), text
    assert "SquirrelWisdom piastre balance has run out" in text
    assert "topped up" in text


def test_another_provider_is_just_the_balance():
    text = e._funds_exhausted_final_answer("Agent error: OpenRouter returned 402 Insufficient funds")
    assert not _MACHINERY.search(text), text
    assert "the balance has run out" in text


def test_the_waiting_remark_has_no_error_text_either(monkeypatch):
    said, calls = [], iter(["Agent error: SquirrelWisdom returned 402 Insufficient funds: the piastre balance is empty",
                            "the answer"])

    async def call():
        return next(calls)

    async def no_wait(_s):
        return None

    monkeypatch.setattr(e.asyncio, "sleep", no_wait)
    try:
        got = asyncio.run(e._call_with_funds_wait(call, "tab", said.append))
    finally:
        e.clear_funds_exhausted()
    assert got == "the answer"
    assert said == ["The SquirrelWisdom piastre balance has run out -- waiting for a top-up."]
