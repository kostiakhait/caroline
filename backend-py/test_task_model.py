"""One task, one model (app/task_model.py). Run: python -m pytest test_task_model.py -q"""

import pytest

from app import pseudo_tab, task_cards as tc, task_model as tm, workspace_dir as ws

CLAUDE, SW = ("haiku", "sonnet", "opus"), ("flash", "pro", "kimi")


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(tm, "enabled", lambda tab_id: True)


def _hold(level):
    card = tc.create("1", "t", "do", level=level)
    return card, tm.hold_of(pseudo_tab.pseudo_tab_id("1", card["id"]), True)


def test_the_model_of_a_task_stands_whatever_the_turns_say():
    card, hold = _hold("strongest")
    for _ in range(4):
        assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0) == ("opus",)
    hold.rest(True)
    assert hold.model("claude") == "opus" and tc.load(card["id"])["model"] == "opus"


def test_it_is_raised_once_and_then_stays():
    _card, hold = _hold("light")
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0) == ("haiku", "opus")
    hold.keep("claude", "opus", "stuck")
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0) == ("opus",) and hold.raised("claude")


def test_in_another_mode_the_level_stands_and_the_model_is_that_modes():
    _card, hold = _hold("strongest")
    tm.rungs_for_turn(hold, "claude", CLAUDE, 0)
    assert tm.rungs_for_turn(hold, "sw", SW, 0) == ("kimi",)


def test_the_dialogue_rises_to_accept_strong_work_and_comes_back_only_when_cold():
    card = tc.create("1", "t", "model", level="strongest")
    tm.rungs_for_turn(tm.CardHold(card["id"]), "claude", CLAUDE, 0)
    tc.set_state(card["id"], tc.ACCEPTANCE)
    hold = tm.hold_of("1")
    first = tm.rungs_for_turn(hold, "claude", CLAUDE, 0)[0]
    floor = tm.floor_of_note(f"{tm.NOTE_HEADER} handed in: {card['id']}", "claude", CLAUDE)
    assert first != "opus" and floor == 2
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, floor)[0] == "opus"
    hold.rest(False)
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0)[0] == "opus"
    hold.rest(True)
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0)[0] == first


def test_reminders_and_channels_are_not_held():
    assert tm.hold_of(pseudo_tab.pseudo_tab_id("1", "r-1"), True) is None and tm.hold_of("tg", True) is None
