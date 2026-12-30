"""The dialogue permission guard runs only when the preliminary assessment of the turn allows an action in the user's
name or with the user's money (2026-12-29, the owner's order); every send and every payment is still checked when made.
Run: python -m pytest test_permission_guard_gate.py -q"""

import asyncio
from types import SimpleNamespace

from app import operations, rung_advice, session_context as sc
from app.chat_session_mixins.permission_guard import PermissionGuardMixin
from app.chat_session_mixins.turn_submission import TurnSubmissionMixin


def _due(tab_id, may_act, armed=None, on_user_message=False, extra_context=None):
    rung_advice.note_may_act(tab_id, may_act)
    tab = SimpleNamespace(tab_id=tab_id, pending_unapproved_action=armed)
    return PermissionGuardMixin._permission_guard_due(tab, on_user_message, extra_context)


def test_a_message_going_out_is_guarded_only_when_the_turn_may_act():
    assert _due("g1", True) is True
    assert _due("g1", None) is True                     # not assessed: the guard runs
    assert _due("g1", False) is False
    assert _due("g1", False, armed="a send waits for a yes") is True   # an armed block is looked at again


def test_a_users_message_runs_the_guard_only_to_clear_a_block_and_resets_the_assessment():
    assert _due("g2", False, on_user_message=True) is False
    assert rung_advice.may_act("g2") is None            # the new turn is not assessed yet
    assert _due("g2", False, armed="waiting", on_user_message=True) is True


def test_an_event_from_outside_is_always_guarded():
    assert _due("g3", False, extra_context="[New Telegram message ...]") is True


def test_a_background_tab_is_not_guarded_unless_a_block_is_armed():
    bg = "4-bg-ak-33e978b44b"                           # an Akinakes agent's tab
    assert _due(bg, None) is False                      # never assessed: still skipped
    assert _due(bg, True, extra_context="Akinakes agent, round 76: messages on the bus.") is False
    assert _due(bg, None, armed="a send waits for a yes") is True


def test_tabs_keep_their_own_assessment():
    rung_advice.note_may_act("t-a", False)
    rung_advice.note_may_act("t-b", True)
    assert rung_advice.may_act("t-a") is False and rung_advice.may_act("t-b") is True


def test_the_advice_records_whether_the_turn_may_act(monkeypatch):
    async def advised(*a, **k):
        return {"start_rung": 0, "why": "small talk", "may_act_for_user": False}

    monkeypatch.setattr(rung_advice, "_advise", advised)
    rung_advice.note_may_act("g4", True)
    asyncio.run(rung_advice.advise("sw", [("a", "x"), ("b", "y"), ("c", "z")], "hi", "", "ws", "g4"))
    assert rung_advice.may_act("g4") is False

    async def failed(*a, **k):
        raise RuntimeError("no runtime")

    monkeypatch.setattr(rung_advice, "_advise", failed)
    asyncio.run(rung_advice.advise("sw", [("a", "x"), ("b", "y"), ("c", "z")], "hi", "", "ws", "g4"))
    assert rung_advice.may_act("g4") is None            # failed: not known, the guard runs


def test_her_own_note_goes_in_without_the_guard():
    seen = {}
    tab = SimpleNamespace(inject_proactive=lambda text, *a, **k: seen.update(text=text, **k) or True)
    assert TurnSubmissionMixin.inject_own_note(tab, "[Internal: automatic recheck ...]", suppress_narration=True)
    assert seen == {"text": "[Internal: automatic recheck ...]", "own_note": True, "suppress_narration": True}


def test_a_payment_is_checked_at_the_call(monkeypatch):
    checked, ran = [], []

    async def guard(tool_name, args):
        checked.append(tool_name)
        return "it affects the user's money, and the user has neither ordered nor approved it."

    async def handler(args, report_progress):
        ran.append(args)
        return {"ok": True}

    monkeypatch.setattr(operations, "get_tab_id", lambda: "tpay")
    sc.register_permission_peek("tpay", lambda: None)
    sc.register_send_action_guard("tpay", guard)
    envelope = asyncio.run(operations.dispatch("visual", "purchase_visual_model", handler, {"model": "m"}))
    assert checked == ["purchase_visual_model"] and not ran and envelope["status"] == "error"
