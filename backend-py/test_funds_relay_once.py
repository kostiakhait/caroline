"""A background turn stopped by an empty balance tells it once a day, not every hour (2027-01-02, live: the same refusal
came 24 times a day for weeks). Run: python -m pytest test_funds_relay_once.py -q"""

import asyncio

import pytest

from app import model_billing
from app import small_model_engine as sme
from app.chat_session import ChatSession

REFUSAL = sme._funds_exhausted_final_answer(model_billing.INSUFFICIENT_FUNDS_TEXT)


@pytest.fixture
def session(tmp_path, monkeypatch):
    sent = []

    async def send(envelope):
        sent.append(envelope)

    async def same(text, *args, **kwargs):
        return text

    async def worth(text, task=None):
        return None

    monkeypatch.setattr("app.plugins.voice_api.translate_text", same)
    monkeypatch.setattr("app.plugins.voice_api.check_background_relay_worth", worth)
    s = ChatSession(tab_id="2", workspace_dir=str(tmp_path), send=send)
    s.sent = sent
    return s


def shown(s):
    return [e["message"]["message"]["content"][0]["text"] for e in s.sent if e.get("type") == "sdk_message"]


def test_the_refusal_is_told_once_even_for_a_reminder(session):
    for _ in range(3):
        asyncio.run(session.deliver_relayed_reply(REFUSAL, task="back up the notes", always=True))
    assert shown(session) == [REFUSAL]


def test_it_is_told_again_a_day_later(session, monkeypatch):
    asyncio.run(session.deliver_relayed_reply(REFUSAL, task="back up the notes", always=True))
    monkeypatch.setattr(type(session), "FUNDS_ANSWER_RELAY_EVERY_S", 0.0)
    asyncio.run(session.deliver_relayed_reply(REFUSAL, task="back up the notes", always=True))
    assert shown(session) == [REFUSAL, REFUSAL]


def test_after_a_working_result_the_next_refusal_is_told(session):
    asyncio.run(session.deliver_relayed_reply(REFUSAL, task="back up the notes", always=True))
    asyncio.run(session.deliver_relayed_reply("The notes are backed up.", task="back up the notes", always=True))
    asyncio.run(session.deliver_relayed_reply(REFUSAL, task="back up the notes", always=True))
    assert shown(session) == [REFUSAL, "The notes are backed up.", REFUSAL]


def test_only_the_refusal_itself_is_recognised():
    assert sme.is_funds_exhausted_answer(REFUSAL)
    assert sme.is_funds_exhausted_answer(sme._funds_exhausted_final_answer("Agent error: OpenRouter returned 402"))
    assert not sme.is_funds_exhausted_answer("The notes are backed up.")
