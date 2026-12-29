"""The rule that decides whether a send-type tool call may run -- plain code,
no model.

Per explicit instruction (2026-10-20), after a real incident: the permission
guard (an LLM judging policy from the dialogue) blocked a Telegram file
Caroline was sending from her OWN account -- "the exact caption has not been
approved" -- and blocked it again after the user's explicit "Разрешаю". The
user's words: "Нам нужно полу-механический контроль, т.е. ЛЛМ проверяет тип
операции и от чьего имени, а алгоритм (!) разрешает или блокирует." So the
model only establishes the facts (turn.permission.identify: what the action
is, whose identity it goes out under, whether the user directly ordered it),
and this table decides:

    nothing to gate (not a communication, not money)        allowed
    communication under the assistant's own identity        allowed
    communication under a persona (crafted sender, Anvar)   allowed  (the user's choice, 2026-10-20)
    communication under the user's own identity             allowed only after the FINAL text was shown to the
                                                            user and he said yes after it (app/own_identity_gate.py);
                                                            an order or an earlier approval is NOT enough (2026-11-20)
    money                                                   allowed only if the user directly ordered this action
                                                            or approved it; blocked otherwise

"Approved" is the open action's own flag, set by the sanction agent from the
user's real messages (app/action_registry.py). The user's own order is the
identify step's explicitly_instructed_by_user fact. For a communication under
the user's own identity this was overturned on 2026-11-20 ("Я хочу видеть финальный текст всегда"): an
order is not enough, nor is an edit he dictated; the final text is shown and answered yes, every time.

A communication whose identity could not be classified ("n/a") is treated as
the user's own -- the side where a wrong guess costs nothing but a question.

An Akinakes agent's session (app/akinakes_agents.py; before it the standing agents, 2026-11-29) has two more lines, and
they win over everything above, the brief included (an agent's purpose is not the user's order for a send or a spend):

    communication under the user's own identity             blocked, except what a soft permission the owner gave in
                                                            advance covers (app/send_permissions.py; owner, 2026-12-02)
    money                                                   blocked always; the reason tells the agent to hand
                                                            the question to the owner (agent_ask_owner)
"""

from __future__ import annotations

from typing import Any, Optional

ASSISTANT_OWN = "assistant_own"
PERSONA = "persona"
COMMUNICATION = "communication"
MONEY = "money"
NONE = "none"

# One rule for every channel (2026-11-30); also shown to the model (policies.py) and on every send tool (loader.py).
SENDING_ACCOUNT_RULE = (
    "Unless the user says the message is to go from THEIR account or in their name, send it from your OWN account, "
    "and never ask which account to use. Read possessives as the speaker means them: \"from your account\" said to "
    "you is yours, \"from my account\" is the user's. A message the user told you to send from your own account is "
    "sent: never ask them whether to send it, when, or whether to wait for something first."
)


def is_own_identity_communication(facts: Optional[dict]) -> bool:
    """A communication that goes out under the user's own name (an unclassified identity counts as his)."""
    facts = facts or {}
    return (facts.get("action_type") or NONE) == COMMUNICATION and facts.get("sender_identity") not in (ASSISTANT_OWN, PERSONA)


def send_block_reason(
    facts: Optional[dict], approved: bool, final_text_reason: Optional[str] = None, final_text_checked: bool = False,
    standing_agent: bool = False,
) -> Optional[str]:
    """None when the call may run; otherwise one sentence for the model,
    saying what needs the user's word. `facts` are turn.permission.identify's;
    `approved` is whether the open action this call belongs to is approved.
    `final_text_reason` / `final_text_checked`: the result of the final-text gate
    (app/own_identity_gate.py), which decides alone for own-identity communication;
    unchecked means blocked. `standing_agent`: the call is made in a standing agent's round (the two lines above)."""
    action_type = (facts or {}).get("action_type") or NONE
    if action_type == NONE:
        return None
    identity = facts.get("sender_identity")
    if action_type == COMMUNICATION and identity in (ASSISTANT_OWN, PERSONA):
        return None
    if standing_agent:
        summary = (facts.get("action_summary") or "this action").strip().rstrip(".")
        if action_type == MONEY:
            return (f"{summary}: a standing agent takes no financial decision. Hand the question to the owner with "
                    "agent_ask_owner, note it in your notebook, and go on with what does not depend on it.")
        return f"{summary}: a standing agent never sends anything in the owner's name. Send as Caroline, or leave it."
    summary = (facts.get("action_summary") or "this action").strip().rstrip(".")
    if is_own_identity_communication(facts):
        summary = (facts.get("action_summary") or "this message").strip().rstrip(".")
        if not final_text_checked:
            return f"{summary}: it goes out under the user's own identity and its final text could not be checked against what the user was shown."
        if not final_text_reason:
            return None
        if facts.get("identity_requested_by_user") in ("assistant", "unspecified"):
            return (f"{summary}: the user did not ask for this to go from their account or in their name. Send it from "
                    "your own account, and do not ask which account to use.")
        return f"{summary}: {final_text_reason}"
    if facts.get("explicitly_instructed_by_user") or approved:
        return None
    if action_type == MONEY:
        return f"{summary}: it affects the user's money, and the user has neither ordered nor approved it."
    return f"{summary}: it goes out under the user's own identity, and the user has neither ordered nor approved it."
