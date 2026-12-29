"""Caroline does not work on an empty piastre balance: the gate in front of every turn (app/topup_gate.py)."""
import asyncio

import pytest

from app import subscription_mode, topup_gate


class Status:
    def __init__(self, balance, logged_in=True):
        self.logged_in, self.balance_pia, self.email, self.balance_error = logged_in, balance, "a@x.org", None


@pytest.fixture
def balance(monkeypatch):
    state = {"pia": 0.0, "reads": 0}

    async def get_sw_status(serve_stale=True):
        state["reads"] += 1
        return Status(state["pia"])

    monkeypatch.setattr(subscription_mode, "get_sw_status", get_sw_status)
    monkeypatch.setattr(subscription_mode, "invalidate_sw_status", lambda: None)
    monkeypatch.setattr(subscription_mode, "load_credentials", lambda: {"email": "a@x.org", "password": "p"})
    topup_gate._known.update(balance=None, at=0.0)
    return state


def test_an_empty_balance_stops_and_a_positive_one_is_believed_for_a_while(balance):
    assert asyncio.run(topup_gate.has_funds()) is False
    assert not topup_gate.known_positive()
    balance["pia"] = 5.0
    assert asyncio.run(topup_gate.has_funds()) is True and topup_gate.known_positive()
    reads = balance["reads"]
    assert asyncio.run(topup_gate.has_funds()) is True and balance["reads"] == reads   # no new reading within the minute


def test_an_unreadable_balance_does_not_stop_her(monkeypatch, balance):
    async def broken(serve_stale=True):
        raise RuntimeError("server down")

    monkeypatch.setattr(subscription_mode, "get_sw_status", broken)
    assert asyncio.run(topup_gate.has_funds()) is True


def test_the_window_answer_decides(monkeypatch, balance):
    async def paid(_id):
        balance["pia"] = 10.0
        return "paid"

    async def closed(_id):
        return "closed"

    monkeypatch.setattr(topup_gate, "_ask_host", paid)
    assert asyncio.run(topup_gate.wait_for_topup()) is True
    balance["pia"] = 0.0
    topup_gate._known.update(balance=None, at=0.0)
    monkeypatch.setattr(topup_gate, "_ask_host", closed)
    assert asyncio.run(topup_gate.wait_for_topup()) is False

    async def paid_but_still_empty(_id):
        return "paid"

    monkeypatch.setattr(topup_gate, "_ask_host", paid_but_still_empty)
    assert asyncio.run(topup_gate.wait_for_topup()) is False


def test_without_a_host_the_request_is_refused(monkeypatch, balance):
    monkeypatch.delenv("CAROLINE_ROCAT_CONTROL", raising=False)
    assert asyncio.run(topup_gate._ask_host("x")) == "closed"
