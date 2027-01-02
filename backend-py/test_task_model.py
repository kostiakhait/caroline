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


def test_the_dialogue_keeps_one_model_and_only_a_refusal_takes_it_up_until_it_is_cold():
    hold = tm.hold_of("1")
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0) == ("sonnet",)      # nothing above it to be raised to
    first = "sonnet"
    hold.keep("claude", "opus", "stopped by a safety filter")
    hold.rest(False)
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0)[0] == "opus"
    hold.rest(True)
    assert tm.rungs_for_turn(hold, "claude", CLAUDE, 0)[0] == first


def test_reminders_and_channels_are_not_held():
    assert tm.hold_of(pseudo_tab.pseudo_tab_id("1", "r-1"), True) is None and tm.hold_of("tg", True) is None


def test_a_dialogue_answer_stopped_by_the_filter_goes_to_the_strongest_once(tmp_path):
    import asyncio

    from app import claude_ladder
    from app.chat_session import ChatSession

    async def go():
        async def send(_envelope):
            pass

        class Client:
            models = []

            async def set_model(self, model):
                self.models.append(model)

        s = ChatSession(tab_id="2", workspace_dir=str(tmp_path), send=send)
        s.client, s.engine_kind = Client(), "claude"
        hold = tm.DialogueHold("2")
        s._ladder = claude_ladder.LadderTurn(user_text="q", hold=hold, rungs=tm.rungs_for_turn(hold, "claude", CLAUDE, 0))
        s._refusal_pending = "bio"
        assert s._refusal_can_move_up() and await s._refusal_on_result()
        assert Client.models == ["opus"] and s._ladder.model == "opus" and hold.model("claude") == "opus"
        s._refusal_pending = "bio"
        assert not s._refusal_can_move_up()
    asyncio.run(go())
