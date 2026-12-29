"""A chain's headless session is closed, with its engine process, once it is idle (app/akinakes_sessions.py).
Run: python -m pytest test_akinakes_sessions.py -q"""

import asyncio

from app import akinakes_sessions


class FakeSession:
    def __init__(self) -> None:
        self.tab_id, self.ended, self.turn_pending, self.queue = "akinakes-c1", False, False, []
        self.client, self.disconnected = object(), []

    def dispose(self) -> None:
        self.ended = True

    async def _safe_disconnect(self, client) -> None:
        self.disconnected.append(client)


def test_an_idle_session_is_closed_with_its_engine():
    session = FakeSession()
    engine = session.client
    sessions = {session.tab_id: session}
    asyncio.run(akinakes_sessions.close_when_idle(sessions, session, idle_s=0.01))
    # disconnected once, by the closer: dispose() must not also interrupt it
    assert sessions == {} and session.ended and session.disconnected == [engine] and session.client is None


def test_a_session_in_a_turn_is_left_until_the_turn_ends():
    session = FakeSession()
    session.turn_pending = True
    sessions = {session.tab_id: session}

    async def scenario():
        closer = asyncio.create_task(akinakes_sessions.close_when_idle(sessions, session, idle_s=0.01))
        await asyncio.sleep(0.05)
        assert sessions and not session.ended
        session.turn_pending = False
        await closer

    asyncio.run(scenario())
    assert sessions == {} and session.ended


def test_a_replaced_session_is_not_touched():
    old, new = FakeSession(), FakeSession()
    sessions = {new.tab_id: new}
    asyncio.run(akinakes_sessions.close_when_idle(sessions, old, idle_s=0.01))
    assert sessions == {new.tab_id: new} and not old.ended and not new.ended
