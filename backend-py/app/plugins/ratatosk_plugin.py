"""ratatosk -- SquirrelWisdom's calls service and the accounts it uses. Writing to people is Delta Chat
(delta_plugin.py). `account`: "owner" is the user's SquirrelWisdom account, "self" Caroline's own."""

from __future__ import annotations

import json
from typing import Any

from app.plugins.loader import Plugin, PluginTool
from app.plugins.notes_api import load_credentials
from app.plugins.ratatosk_api import conference_link, create_conference
from app.plugins.ratatosk_own_account import (
    ensure_own_ratatosk_account,
    get_own_v2_session,
    has_own_ratatosk_account,
    own_ratatosk_email,
)
from app.plugins.sw_api import mint_v2_session
from app.session_context import get_send
from app.sw_gate import require_sw_or_prompt
from app.workspace_dir import WORKSPACE_DIR


DEFAULT_ACCOUNT = "self"


async def resolve_ratatosk_session(account: str, background: bool = False) -> tuple[str, str]:
    """Per explicit instruction (2026-10-13): renamed from _resolve_session
    (parameter `as_`) and exported (no longer private) so ratatosk_channel.py
    can reuse the exact same gate+credentials+mint_v2_session logic for the
    owner account's own automatic polling, instead of duplicating it.

    `background`: the channel's poll loop, outside any ChatSession turn. There get_send() raised, so every
    owner tick from 2026-10-13 to 2026-11-22 ended "skipped (No active session send() context ...)" -- the
    owner's account was never polled once. With no window to open from there, it is signed in or not, and the
    session is the shared cached one (login_api.get_cached_v2_session), not a fresh login every 15 s."""
    if account == "owner" and background:
        from app.login_api import get_cached_v2_session

        creds = load_credentials()
        if creds is None:
            raise RuntimeError("the owner is not signed in to SquirrelWisdom")
        session = await get_cached_v2_session()
        if not session:
            raise RuntimeError("no SquirrelWisdom session for the owner right now")
        return session, creds["email"]
    if account == "owner":
        gate = await require_sw_or_prompt(get_send())
        if not gate.ok:
            raise RuntimeError(gate.message)
        creds = load_credentials()
        assert creds is not None  # gate.ok guarantees this
        session = await mint_v2_session(creds["email"], creds["password"])
        return session, creds["email"]
    if not has_own_ratatosk_account(WORKSPACE_DIR):
        raise RuntimeError("Caroline has no Ratatosk account yet -- use ensure_ratatosk_own_account first.")
    session = await get_own_v2_session(WORKSPACE_DIR)
    email = own_ratatosk_email(WORKSPACE_DIR)
    assert email is not None
    return session, email


async def ratatosk_identity_status(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    owner_creds = load_credentials()
    caroline_email = own_ratatosk_email(WORKSPACE_DIR) if has_own_ratatosk_account(WORKSPACE_DIR) else None
    payload = {
        "owner": {"loggedIn": True, "email": owner_creds["email"]} if owner_creds else {"loggedIn": False},
        "self": {"registered": True, "email": caroline_email} if caroline_email else {"registered": False},
    }
    return {"text": json.dumps(payload, ensure_ascii=False)}


async def ensure_ratatosk_own_account(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    result = await ensure_own_ratatosk_account(WORKSPACE_DIR)
    if not result["ok"]:
        return {"text": f"Failed: {result['error']}", "is_error": True}
    return {"text": f"Caroline's Ratatosk account: {result['email']}"}


async def ratatosk_create_conference(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    session, sender_email = await resolve_ratatosk_session(args.get("account") or DEFAULT_ACCOUNT)
    room = await create_conference(session)
    how = (f"a new meeting hosted by {sender_email}: anyone with the whole link may ask to join (the host lets guests "
           "in); it is end-to-end encrypted and its key is the part of the link after #, so give the link complete")
    return {"text": json.dumps({"room": room.partition("#")[0], "link": conference_link(room), "what": how}, ensure_ascii=False)}


_ACCOUNT_DESC = '"owner" acts as the user\'s SquirrelWisdom account, "self" (the default) as your own.'


PLUGIN = Plugin(
    name="ratatosk",
    tools=[
        PluginTool(
            "ratatosk_identity_status",
            "The two SquirrelWisdom accounts used for calls: the user\'s and your own, and whether each is there.",
            {}, ratatosk_identity_status,
        ),
        PluginTool("ensure_ratatosk_own_account", "Register your own SquirrelWisdom account when you have none.",
                   {}, ensure_ratatosk_own_account),
        PluginTool(
            "ratatosk_create_conference",
            "Create a video meeting and get its link. Send the link with delta_send_message. " + _ACCOUNT_DESC,
            {"account": str | None}, ratatosk_create_conference,
        ),
    ],
)
