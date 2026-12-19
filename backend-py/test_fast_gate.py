"""The fast lane in front of the engine (turn_submission.py's _fast_gate_applies, small_model_turn.py's
_fast_lane_declined_to_engine). Run: python -m pytest test_fast_gate.py -q"""

import asyncio

import pytest

from app.chat_session import ChatSession
from app.chat_session_shared import save_chat_mode


@pytest.fixture
def session(tmp_path, monkeypatch):
    async def send(envelope):
        pass

    s = ChatSession(tab_id="1", workspace_dir=str(tmp_path), send=send)
    save_chat_mode(s.workspace_dir, s.tab_id, "sw")
    monkeypatch.setattr("app.topup_gate.known_positive", lambda: True)
    s.to_engine = []
    real_submit = s.submit

    def submit(text, attachments=None, is_real_user=True, is_voice=False, **kw):
        if kw.get("skip_fast"):
            s.to_engine.append(text)
            return
        real_submit(text, attachments, is_real_user, is_voice, **kw)

    s.submit = submit
    s.started = []
    s._start_small_model_turn = lambda text, attachments, real, voice, *a, **k: (
        setattr(s, "small_model_active", True), setattr(s, "turn_pending", True),
        setattr(s, "small_model_turn_is_real_user", True), s.started.append(text))
    return s


def test_a_sw_tab_asks_the_fast_lane_first_and_other_tabs_do_not(session):
    async def scenario():
        session.submit("привет")
        return list(session.started), session._fast_only_turn

    started, fast_only = asyncio.run(scenario())
    assert started == ["привет"] and fast_only
    for mode in ("claude", "openai"):
        assert not session._fast_gate_applies(mode, "привет", [], True)


def test_the_gate_leaves_attachments_internal_turns_and_a_busy_tab_alone(session):
    assert session._fast_gate_applies("sw", "hi", [], True)
    assert not session._fast_gate_applies("sw", "hi", [{"name": "a"}], True)
    assert not session._fast_gate_applies("sw", "hi", [], False)
    async def busy():
        session.turn_pending = True
        return session._fast_gate_applies("sw", "hi", [], True)

    assert not asyncio.run(busy())


def test_a_declined_message_goes_to_the_engine_with_what_came_meanwhile_in_order(session):
    async def scenario():
        session.submit("проверь почту")
        session.submit("и календарь тоже")             # arrives while the fast lane is asked
        session._fast_lane_declined_to_engine("проверь почту", False)

    asyncio.run(scenario())
    assert session.to_engine == ["проверь почту", "и календарь тоже"]
    assert not session._fast_only_turn and not session.small_model_active and not session.turn_pending
