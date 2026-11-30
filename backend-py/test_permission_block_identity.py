"""An unanswered question of hers holds back sends under the user's name, not her own correspondence."""

import asyncio

from app import operations, session_context as sc


def _dispatch(monkeypatch, own):
    stopped, ran = [], []

    async def guard(tool_name, args):
        sc.note_send_identity("tp", own)
        return None

    async def handler(args, report_progress):
        ran.append(args)
        return {"text": "sent"}

    monkeypatch.setattr(operations, "get_tab_id", lambda: "tp")
    sc.register_permission_blocker("tp", lambda name, args: stopped.append(name) or "waiting for a yes")
    sc.register_permission_peek("tp", lambda: "waiting for a yes")
    sc.register_send_action_guard("tp", guard)
    envelope = asyncio.run(operations.dispatch("telegram", "x_send_message", handler, {"text": "hi"}))
    return envelope, stopped, ran


def test_own_send_goes_through(monkeypatch):
    envelope, stopped, ran = _dispatch(monkeypatch, True)
    assert ran and not stopped and envelope["status"] != "error"


def test_send_under_the_users_name_is_held(monkeypatch):
    envelope, stopped, ran = _dispatch(monkeypatch, False)
    assert stopped and not ran and envelope["status"] == "error"
