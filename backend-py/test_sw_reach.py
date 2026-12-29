"""Caroline does not work without squirrelwisdom.com (owner, 2026-12-21): a request that does not get through marks the server
out of reach, no turn starts while it is, the status bar says so, and the queued turns go on once the server answers again.
Run: python -m pytest test_sw_reach.py -q"""

import asyncio

import httpx
import pytest

from app import sw_reach
from app.chat_session import ChatSession
from app.plugins import sw_api


@pytest.fixture(autouse=True)
def reachable():
    sw_reach.answered()
    yield
    sw_reach.answered()


@pytest.fixture
def session(tmp_path):
    sent = []

    async def send(envelope):
        sent.append(envelope)

    s = ChatSession(tab_id="2", workspace_dir=str(tmp_path), send=send)
    s.sent = sent
    return s


def _post_with(monkeypatch, outcome):
    async def post(self, url, json=None, **_):
        if isinstance(outcome, Exception):
            raise outcome
        return httpx.Response(outcome, json={".status": "ok"}, request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)


async def _no_sleep(*_a, **_k):
    return None


def test_a_request_that_does_not_get_through_marks_the_server_out_of_reach_and_an_answer_clears_it(monkeypatch):
    _post_with(monkeypatch, httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol"))
    with pytest.raises(httpx.ConnectError):
        asyncio.run(sw_api._post_json({"command": "x"}))
    assert "ConnectError" in (sw_reach.unreachable_reason() or "")

    _post_with(monkeypatch, 502)          # the gateway says the server is down: still out of reach
    with pytest.raises(sw_api.SwApiError):
        asyncio.run(sw_api._post_json({"command": "x"}))
    assert sw_reach.unreachable_reason() == "HTTP 502"

    _post_with(monkeypatch, 200)
    asyncio.run(sw_api._post_json({"command": "x"}))
    assert sw_reach.unreachable_reason() is None


def test_an_error_of_the_application_means_the_server_is_there(monkeypatch):
    sw_reach.failed("ConnectError")
    _post_with(monkeypatch, 500)
    with pytest.raises(sw_api.SwApiError):
        asyncio.run(sw_api._post_json({"command": "x"}))
    assert sw_reach.unreachable_reason() is None


def test_no_turn_starts_without_the_server_the_status_says_so_and_the_queue_goes_on_when_it_answers(session, monkeypatch):
    from app import topup_gate

    monkeypatch.setattr(topup_gate, "known_positive", lambda: True)
    pushed = []
    monkeypatch.setattr(session, "_push_message", lambda *a, **k: pushed.append(a[0]))

    async def scenario():
        sw_reach.failed("ConnectError: getaddrinfo failed")
        session._check_funds_exhaustion_status()
        session.submit("Давай ты проверишь за час до вылета", [], is_real_user=True)
        await asyncio.sleep(0)
        assert pushed == [] and len(session.funds_blocked_queued_turns) == 1
        state, reason = session._compute_public_status()
        assert state == "recovering" and reason.startswith(sw_reach.UNREACHABLE_TEXT)

        drained = []
        monkeypatch.setattr(session, "submit", lambda text, *a, **k: drained.append(text))
        sw_reach.answered()
        session._check_funds_exhaustion_status()
        await asyncio.sleep(0)
        assert drained == ["Давай ты проверишь за час до вылета"] and session.funds_blocked_queued_turns == []
        assert session._compute_public_status()[1] != sw_reach.UNREACHABLE_TEXT

    asyncio.run(scenario())
