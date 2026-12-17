"""A reminder's pseudo-session must outlive a turn that ended on the usage cap
(app/pseudo_tab.py): disposing it cancelled the session's own 90s retry, and
the 10:00 and 12:00 mailbox checks of 2026-10-23 were lost that way.
Run: python -m pytest test_pseudo_tab_retry.py -q"""

import asyncio

import pytest

from app import pseudo_tab


class FakeSession:
    def __init__(self):
        self.api_retry_timer = None
        self.one_shot_followup_timer = None
        self.ended = False
        self.disposed = False

    def dispose(self):
        self.disposed = True
        self.ended = True


RESULT = {"type": "sdk_message", "message": {"type": "result"}}
CAP_REPORT = {"type": "sdk_message", "message": {"type": "assistant", "message": {"content": [{"type": "text", "text": "You've hit your session limit"}]}}}


@pytest.fixture
def session(monkeypatch):
    fake = FakeSession()
    pseudo_id = pseudo_tab.pseudo_tab_id("1", "reminder-1")
    monkeypatch.setitem(pseudo_tab._pseudo_sessions, pseudo_id, fake)
    yield fake
    pseudo_tab._pseudo_sessions.pop(pseudo_id, None)
    pseudo_tab._pseudo_turn_last_visible_text.pop(pseudo_id, None)


def send_events(*events):
    relayed = []

    class Target:
        async def deliver_relayed_reply(self, text, task=None, is_voice=False):
            relayed.append(text)

    send = pseudo_tab._make_pseudo_session_send("1", pseudo_tab.pseudo_tab_id("1", "reminder-1"), lambda _tab: Target())

    async def run():
        for event in events:
            await send(event)
        await asyncio.sleep(0)

    asyncio.run(run())
    return relayed


@pytest.mark.parametrize("timer", ["api_retry_timer", "one_shot_followup_timer"])
def test_a_turn_ended_on_the_cap_keeps_the_session_and_relays_nothing(session, timer):
    setattr(session, timer, object())
    assert send_events(CAP_REPORT, RESULT) == []
    assert not session.disposed
    assert pseudo_tab.is_waiting_on_retry("1", "reminder-1")


def test_the_real_reply_after_the_retry_disposes_and_relays(session):
    session.one_shot_followup_timer = object()
    send_events(CAP_REPORT, RESULT)
    session.one_shot_followup_timer = None            # the retry fired
    answer = {"type": "sdk_message", "message": {"type": "assistant", "message": {"content": [{"type": "text", "text": "2 new letters"}]}}}
    assert send_events(answer, RESULT) == ["2 new letters"]
    assert session.disposed
    assert not pseudo_tab.is_waiting_on_retry("1", "reminder-1")


def test_activity_id_from_pseudo():
    assert pseudo_tab.activity_id_from_pseudo(pseudo_tab.pseudo_tab_id("5", "91d4cf25")) == "91d4cf25"


def test_a_normal_turn_is_disposed_as_before(session):
    send_events(RESULT)
    assert session.disposed


def test_no_session_is_not_waiting():
    assert not pseudo_tab.is_waiting_on_retry("1", "no-such-reminder")
