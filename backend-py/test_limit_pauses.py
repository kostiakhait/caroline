"""One pause for everybody on a used-up limit (app/limit_pauses.py). Run: python -m pytest test_limit_pauses.py -q"""

import pytest

from app import limit_pauses as lp, workspace_dir as ws


@pytest.fixture(autouse=True)
def clock(tmp_path, monkeypatch):
    now = {"t": 100.0, "acc": "A"}
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(lp, "account_of", lambda mode: f"{mode}-{now['acc']}")
    monkeypatch.setattr(lp.time, "monotonic", lambda: now["t"])
    lp.reset_for_tests()
    yield now
    lp.reset_for_tests()


def test_the_pause_begins_once_and_only_for_its_mode():
    assert lp.hit("claude", "1", "cc_cli_limit_message") is True
    assert lp.hit("claude", "2", "cc_cli_limit_message") is False
    assert lp.paused("claude") and not lp.paused("sw") and not lp.paused("openai")


def test_one_asks_every_interval_and_an_answer_lets_them_go_one_by_one(clock):
    went = []
    lp.hit("claude", "1", "x")
    lp.LimitWait("claude", "1-bg-r", lambda: went.append("reminder"), dialogue=False)
    lp.LimitWait("claude", "1", lambda: went.append("dialogue"), dialogue=True)
    assert lp.move_waits() is False
    clock["t"] += lp.PROBE_EVERY_S
    assert lp.move_waits() is True and went == ["dialogue"]
    assert lp.move_waits() is False and went == ["dialogue"]          # nobody else asks meanwhile
    lp.answered("claude")
    assert lp.move_waits() and went == ["dialogue", "reminder"] and not lp.move_waits()


def test_another_account_ends_the_pause_and_is_told_once(clock):
    assert lp.changed_accounts() == []
    lp.hit("claude", "1", "x")
    clock["acc"] = "B"
    assert sorted(lp.changed_accounts()) == ["claude", "openai", "sw"] and not lp.paused("claude")
    assert lp.changed_accounts() == []


def test_an_unreadable_account_is_no_change(clock, monkeypatch):
    lp.changed_accounts()
    monkeypatch.setattr(lp, "account_of", lambda mode: None)
    assert lp.changed_accounts() == []


def test_a_pause_survives_a_restart():
    lp.hit("openai", "1", "x")
    lp.reset_for_tests()
    assert lp.paused("openai") and lp.probe_due("openai")


def test_a_refusal_whose_reset_time_has_passed_is_no_limit_any_more():
    now = lp.time.time()
    assert lp.still_rejected({"status": "rejected", "resets_at": now + 60}) and lp.still_rejected({"status": "rejected", "resets_at": None})
    assert not lp.still_rejected({"status": "rejected", "resets_at": now - 1})
    assert not lp.still_rejected({"status": "allowed"}) and not lp.still_rejected(None)
