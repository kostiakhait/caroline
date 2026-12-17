"""The send rule (app/permission_policy.py): the model establishes the facts,
this table decides. Run: python -m pytest test_permission_policy.py -q"""

import pytest

from app.permission_policy import send_block_reason


def facts(action_type="communication", identity="user_own", ordered=False, summary="Send the file to Olga"):
    return {"action_type": action_type, "sender_identity": identity, "explicitly_instructed_by_user": ordered,
            "action_summary": summary}


@pytest.mark.parametrize("given", [None, {}, facts(action_type="none")])
def test_nothing_to_gate_is_allowed(given):
    assert send_block_reason(given, approved=False) is None


@pytest.mark.parametrize("identity", ["assistant_own", "persona"])
def test_the_assistants_own_account_and_a_persona_are_always_allowed(identity):
    assert send_block_reason(facts(identity=identity), approved=False) is None


def test_the_incident_of_2026_10_20_a_send_from_carolines_own_telegram_needs_nothing():
    # "Caroline is about to send the file ... from her own Telegram account", caption never approved
    assert send_block_reason(facts(identity="assistant_own", ordered=False), approved=False) is None


@pytest.mark.parametrize("identity", ["user_own", "n/a", None])
def test_a_send_as_the_user_is_decided_by_the_final_text_gate_alone(identity):
    # an order or an approval is not enough (2026-11-20): only the gate's verdict counts
    unchecked = send_block_reason(facts(identity=identity, ordered=True), approved=True)
    assert unchecked and "final text could not be checked" in unchecked
    blocked = send_block_reason(facts(identity=identity, ordered=True), approved=True, final_text_reason="not shown yet.", final_text_checked=True)
    assert blocked and blocked.endswith("not shown yet.") and "Send the file to Olga" in blocked
    assert send_block_reason(facts(identity=identity), approved=False, final_text_reason=None, final_text_checked=True) is None


def test_money_needs_an_order_or_an_approval_whoever_pays():
    reason = send_block_reason(facts(action_type="money", identity="n/a", summary="Pay the invoice"), approved=False)
    assert reason and "money" in reason
    assert send_block_reason(facts(action_type="money", identity="assistant_own"), approved=False)
    assert send_block_reason(facts(action_type="money", ordered=True), approved=False) is None
    assert send_block_reason(facts(action_type="money"), approved=True) is None


@pytest.mark.parametrize("requested", ["assistant", "unspecified"])
def test_a_send_as_the_user_that_he_did_not_ask_for_goes_back_to_her_own_account(requested):
    given = {**facts(), "identity_requested_by_user": requested}
    reason = send_block_reason(given, approved=False, final_text_reason="not shown yet.", final_text_checked=True)
    assert "your own account" in reason and "not shown yet" not in reason
    # shown to him and answered yes: it is his send now
    assert send_block_reason(given, approved=False, final_text_reason=None, final_text_checked=True) is None


def test_a_send_he_asked_to_come_from_him_waits_for_the_final_text():
    given = {**facts(), "identity_requested_by_user": "user"}
    reason = send_block_reason(given, approved=False, final_text_reason="not shown yet.", final_text_checked=True)
    assert reason.endswith("not shown yet.")


def test_send_tools_with_an_account_argument_carry_the_rule():
    from app.permission_policy import SENDING_ACCOUNT_RULE
    from app.plugins.loader import PluginTool, _with_account_rule

    async def handler(args, rp):
        return {}

    send = PluginTool("x_send_message", "Sends.", {"account": str, "text": str}, handler)
    read = PluginTool("x_read", "Reads.", {"account": str}, handler)
    assert SENDING_ACCOUNT_RULE in _with_account_rule(send).description
    assert _with_account_rule(read).description == "Reads."
