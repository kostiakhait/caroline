"""app/send_identity.py: whose name a send goes out under, read from the call's own arguments."""

import json

import pytest

from app import send_identity as si


@pytest.fixture()
def ws(tmp_path):
    (tmp_path / "wizard.json").write_text(json.dumps({"emailRoles": {
        "Owner@Example.com": "owner", "assistant@example.com": "caroline",
    }}), encoding="utf-8")
    return str(tmp_path)


@pytest.mark.parametrize("tool", ["telegram_send_message", "whatsapp_send_file", "signal_send_message",
                                  "slack_send_message", "messenger_send_message", "ratatosk_send_message"])
def test_messenger_account(tool, ws):
    assert si.resolve(tool, {"chat": "1", "text": "hi"}, ws) == si.ASSISTANT_OWN       # default "self"
    assert si.resolve(tool, {"text": "hi", "account": "self"}, ws) == si.ASSISTANT_OWN
    assert si.resolve(tool, {"text": "hi", "account": "owner"}, ws) == si.USER_OWN
    assert si.resolve(tool, {"text": "hi", "account": "someone"}, ws) is None


def test_linkedin_defaults_to_owner(ws):
    assert si.resolve("linkedin_send_message", {"threadId": "t", "text": "hi"}, ws) == si.USER_OWN
    assert si.resolve("linkedin_send_message", {"text": "hi", "account": "self"}, ws) == si.ASSISTANT_OWN


def test_fixed_sides(ws):
    assert si.resolve("discord_send_message", {"channel": "c", "text": "x"}, ws) == si.ASSISTANT_OWN
    assert si.resolve("companion_sms_send", {"to": "+1", "text": "x"}, ws) == si.USER_OWN
    assert si.resolve("anvar_send_first_email", {"agent": "a", "to": "b@c.d"}, ws) == si.PERSONA


def test_email_by_mailbox_role(ws):
    assert si.resolve("email_send", {"to": ["x@y.z"], "subject": "s", "text": "t"}, ws) == si.ASSISTANT_OWN   # relay
    assert si.resolve("email_send", {"address": "assistant@example.com", "to": ["x@y.z"]}, ws) == si.ASSISTANT_OWN
    assert si.resolve("email_send_reply", {"address": "owner@example.com", "uid": 1}, ws) == si.USER_OWN
    # Her mailbox showing the owner's From is still the owner's name.
    assert si.resolve("email_send", {"address": "assistant@example.com", "from": "Owner <owner@example.com>"}, ws) == si.USER_OWN
    assert si.resolve("email_send", {"address": "unknown@example.com"}, ws) is None


def test_email_batch(ws):
    mine = {"address": "assistant@example.com", "text": "a"}
    his = {"address": "owner@example.com", "text": "b"}
    assert si.resolve("email_send_batch", {"messages": [mine, mine]}, ws) == si.ASSISTANT_OWN
    assert si.resolve("email_send_batch", {"messages": [mine, his]}, ws) == si.USER_OWN
    assert si.resolve("email_send_batch", {"messages": [mine, {"address": "unknown@example.com"}]}, ws) is None
    assert si.owner_messages("email_send_batch", {"messages": [mine, his]}, ws) == [his]


def test_unknown_tool_left_to_the_model(ws):
    assert si.resolve("some_new_send", {"text": "x"}, ws) is None
    assert si.owner_messages("some_new_send", {"text": "x"}, ws) == [{"text": "x"}]


# --- the send check itself (chat_session_mixins/permission_guard.py's _check_action_before_send) ---

import asyncio

from app.action_registry import ActionRegistry
from app.chat_session_mixins.permission_guard import PermissionGuardMixin


class _Session(PermissionGuardMixin):
    def __init__(self, ws):
        self.tab_id, self.workspace_dir, self.approval_bridge_tab_id = "t-send-identity", ws, None
        self.pending_unapproved_action = None
        self.action_registry = ActionRegistry()

    def _narration_task(self):
        return "task"

    def _dialogue_with_note(self, extra):
        return extra or ""

    def _persist_action_state(self):
        pass

    async def _final_text_gate(self, tool_name, args, summary):
        return "not shown yet.", True


def _patch_models(monkeypatch, identify_result):
    calls = []
    from app.plugins import voice_api

    async def summarize(tool, args, *a, **k):
        calls.append("summary")
        return "a send"

    async def identify(*a, **k):
        calls.append("identify")
        return identify_result

    monkeypatch.setattr(voice_api, "summarize_action", summarize)
    monkeypatch.setattr(voice_api, "_identify_pending_action_locally", identify)
    return calls


def test_her_own_send_never_reaches_a_model(ws, monkeypatch):
    calls = _patch_models(monkeypatch, {"action_type": "communication", "sender_identity": "user_own"})
    session = _Session(ws)
    from app.session_context import send_was_own
    assert asyncio.run(session._check_action_before_send("telegram_send_message", {"chat": "1", "text": "hi", "account": "self"})) is None
    assert calls == [] and send_was_own(session.tab_id) and session.pending_unapproved_action is None


def test_an_owner_send_is_gated_even_when_the_model_misreads_or_fails(ws, monkeypatch):
    for result in ({"action_type": "communication", "sender_identity": "assistant_own"}, None):
        _patch_models(monkeypatch, result)
        session = _Session(ws)
        reason = asyncio.run(session._check_action_before_send("telegram_send_message", {"chat": "1", "text": "hi", "account": "owner"}))
        assert reason and session.pending_unapproved_action == reason


def test_a_send_in_the_owners_name_with_no_session_is_stopped(monkeypatch, tmp_path):
    from app import session_context, workspace_dir

    monkeypatch.setattr(workspace_dir, "WORKSPACE_DIR", str(tmp_path))
    blocked = asyncio.run(session_context.check_send_action(None, "telegram_send_message", {"chat": "1", "text": "x", "account": "owner"}))
    assert blocked and "owner's name" in blocked
    assert asyncio.run(session_context.check_send_action(None, "telegram_send_message", {"chat": "1", "text": "x"})) is None


def test_a_facebook_post_or_comment_is_checked_as_a_send(ws):
    from app import operations

    assert operations._is_send("facebook_post") and operations._guarded_action("facebook_comment")
    assert si.resolve("facebook_post", {"text": "x"}, ws) == si.USER_OWN                     # default: the owner's
    assert si.resolve("facebook_comment", {"postUrl": "u", "text": "x", "account": "self"}, ws) == si.ASSISTANT_OWN
