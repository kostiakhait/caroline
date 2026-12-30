"""Whose name a send goes out under, read from the call itself -- plain code, no model (2026-12-02, owner's order).

The identity of a send used to be judged by a model (turn.permission.identify) from the dialogue and a model-written
retelling of the call. Live, 2026-11-29..12-02: every Telegram send of hers went out with account "self" (or none,
whose default is "self") -- and six of them were classed as the owner's own, blocked, and her background
conversations died, while the very same arguments passed minutes later. Whose account a call uses is a fact of its
arguments, so it is read here; the model is asked only when the call does not say (an unknown tool, a mailbox no
role was given to).

    a messenger tool's `account`         "owner" -> the owner's own; "self" -> hers; absent -> the tool's default
    a tool that only has one side        her bot (Discord) -> hers; the owner's phone (SMS) -> the owner's own
    a persona's tool (Anvar)             the persona
    e-mail                               the mailbox it authenticates as (`address`) and the From it shows (`from`),
                                         by the roles the setup gave the mailboxes (wizard.json emailRoles):
                                         any owner mailbox -> the owner's own; all hers, or the shared no_reply relay
                                         (no address, no from) -> hers; a mailbox with no role -> unknown
"""

from __future__ import annotations

from email.utils import getaddresses
from typing import Any, Optional

USER_OWN = "user_own"
ASSISTANT_OWN = "assistant_own"
PERSONA = "persona"

# Two-account messengers: the tool's default account when the call names none.
_ACCOUNT_DEFAULT = {
    "telegram_send_message": "self", "telegram_send_file": "self",
    "whatsapp_send_message": "self", "whatsapp_send_file": "self",
    "signal_send_message": "self", "signal_send_file": "self",
    "slack_send_message": "self",
    "messenger_send_message": "self", "messenger_send_file": "self",
    "delta_send_message": "self", "delta_send_file": "self",
    "linkedin_send_message": "owner",   # web_service_channel.DEFAULT_ACCOUNT
    "facebook_post": "owner", "facebook_comment": "owner",
}
_FIXED = {
    "discord_send_message": ASSISTANT_OWN,   # bot-only (discord_plugin.py)
    "companion_sms_send": USER_OWN,          # the owner's own phone number
    "anvar_send_first_email": PERSONA,
    # The Akinakes agent bus (app/agent_bus.py) never leaves this device: a message on it goes to Caroline's own tabs and
    # agents, never to anyone in the owner's name. Which tab an agent may write to is checked by akinakes_agents.send (plan
    # 1e: 2026-12-29 22:25 the modeller's reports to its own tab were classed as the owner's sends and blocked).
    "agent_send": ASSISTANT_OWN,
    "agent_ask_owner": ASSISTANT_OWN,
    "agent_request_agent": ASSISTANT_OWN,
}
_EMAIL_TOOLS = frozenset({"email_send", "email_send_reply"})


def _account_identity(tool_name: str, args: dict[str, Any]) -> Optional[str]:
    account = str(args.get("account") or _ACCOUNT_DEFAULT[tool_name]).strip().lower()
    return {"owner": USER_OWN, "self": ASSISTANT_OWN}.get(account)


def _addresses(value: Any) -> set[str]:
    values = value if isinstance(value, list) else [value]
    return {addr.strip().lower() for _, addr in getaddresses([str(v) for v in values if v]) if addr.strip()}


def _email_identity(args: dict[str, Any], roles: dict[str, str]) -> Optional[str]:
    used = _addresses(args.get("address")) | _addresses(args.get("from"))
    if not used:
        return ASSISTANT_OWN   # the shared no_reply relay
    kinds = {roles.get(addr) for addr in used}
    if "owner" in kinds:
        return USER_OWN
    if kinds == {"caroline"}:
        return ASSISTANT_OWN
    return None


def email_roles(workspace_dir: str) -> dict[str, str]:
    from app import wizard   # late: wizard pulls in the settings mirror
    roles = wizard.load(workspace_dir).get("emailRoles") or {}
    return {str(k).strip().lower(): str(v) for k, v in roles.items()} if isinstance(roles, dict) else {}


def resolve(tool_name: str, args: dict[str, Any] | None, workspace_dir: str) -> Optional[str]:
    """USER_OWN, ASSISTANT_OWN or PERSONA when the call itself says whose name it goes out under; None when it does
    not (then the model judges, as before)."""
    args = args or {}
    if tool_name in _FIXED:
        return _FIXED[tool_name]
    if tool_name in _ACCOUNT_DEFAULT:
        return _account_identity(tool_name, args)
    if tool_name in _EMAIL_TOOLS:
        return _email_identity(args, email_roles(workspace_dir))
    if tool_name == "email_send_batch":
        messages = args.get("messages")
        if not isinstance(messages, list) or not messages:
            return None
        roles = email_roles(workspace_dir)
        kinds = {_email_identity(m if isinstance(m, dict) else {}, roles) for m in messages}
        if USER_OWN in kinds:
            return USER_OWN
        return ASSISTANT_OWN if kinds == {ASSISTANT_OWN} else None
    return None


def owner_messages(tool_name: str, args: dict[str, Any] | None, workspace_dir: str) -> list[dict[str, Any]]:
    """The argument sets whose text goes out under the owner's name (or may: no role known), each checked on its own
    by the final-text gate: every message of a batch that is not hers, the call itself otherwise. A batch used to be
    checked as one call with no body, which the gate let through."""
    args = args or {}
    if tool_name == "email_send_batch" and isinstance(args.get("messages"), list):
        roles = email_roles(workspace_dir)
        return [m for m in args["messages"] if isinstance(m, dict) and _email_identity(m, roles) not in (ASSISTANT_OWN, PERSONA)]
    return [args]
