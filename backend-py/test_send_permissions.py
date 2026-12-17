"""app/send_permissions.py: the owner's soft permissions, given in advance, for sends in his name."""

import asyncio

from app import dialogue_log, send_permissions as sp
from app.microagents import send_permission as judge

WORDS = "Ольге в телеграме про созвоны можешь писать от моего имени без показа"


def _said(ws, tab="1", text=WORDS, track=""):
    dialogue_log.append(ws, tab, dialogue_log.USER, text, **({"track": track} if track else {}))


def test_a_permission_needs_the_owners_own_words_and_a_scope(tmp_path):
    ws = str(tmp_path)
    assert sp.grant(ws, ["1"], WORDS, recipient="Olga")[0] is None              # he never said it
    _said(ws, track="incoming:telegram")                                        # a message TO him is not his word
    assert sp.grant(ws, ["1"], WORDS, recipient="Olga")[0] is None
    _said(ws)
    assert sp.grant(ws, ["1"], WORDS)[0] is None                                # no recipient, channel or topic
    pid, why = sp.grant(ws, ["1"], WORDS, recipient="Olga", channel="telegram", topic="calls")
    assert pid and not why and sp.active(ws)[pid]["topic"] == "calls"
    assert sp.revoke(ws, pid) and sp.active(ws) == {} and not sp.revoke(ws, pid)


def test_covering_asks_the_judge_only_when_there_is_a_permission(tmp_path, monkeypatch):
    ws = str(tmp_path)
    seen = []

    async def covering_id(permissions, send):
        seen.append(send)
        return next(iter(permissions))

    monkeypatch.setattr(judge, "covering_id", covering_id)
    assert asyncio.run(sp.covering(ws, "telegram_send_message", {"chat": "177", "text": "hi"}, "hi")) is None and not seen
    _said(ws)
    pid, _ = sp.grant(ws, ["1"], WORDS, recipient="Olga")
    assert asyncio.run(sp.covering(ws, "companion_sms_send", {"to": "+1555", "text": "hi"}, "hi")) == pid
    assert seen[0]["channel"] == "sms" and seen[0]["recipient"] == "+1555"


def test_the_judge_prompt_and_answer_check():
    permissions = {"p-1": {"recipient": "Olga", "channel": "", "topic": "calls", "quote": "q"}}
    prompt = judge.prompt_covers({"permissions": permissions, "send": {"channel": "telegram", "text": "link"}}, None)
    assert "p-1: recipient: Olga; topic: calls" in prompt and "channel: telegram" in prompt and "EVERY part" in prompt
    assert judge.verify_covers({"permissions": permissions}, {"covered_by": None}) is None
    assert judge.verify_covers({"permissions": permissions}, {"covered_by": "p-1"}) is None
    assert judge.verify_covers({"permissions": permissions}, {"covered_by": "p-9"})


def test_the_final_text_gate_lets_a_covered_send_go_but_never_one_with_blanks(tmp_path, monkeypatch):
    from app.chat_session_mixins.permission_guard import PermissionGuardMixin

    ws = str(tmp_path)

    class Session(PermissionGuardMixin):
        tab_id, workspace_dir, approval_bridge_tab_id = "1", ws, None

    async def covering_id(permissions, send):
        return next(iter(permissions)) if permissions else None

    monkeypatch.setattr(judge, "covering_id", covering_id)
    args = {"chat": "177", "text": "Ольга, ссылка на созвон", "account": "owner"}
    reason, checked = asyncio.run(Session()._final_text_gate("telegram_send_message", args, "a send"))
    assert checked and reason and "not been shown" in reason                    # no permission: shown first
    _said(ws)
    sp.grant(ws, ["1"], WORDS, recipient="Olga")
    assert asyncio.run(Session()._final_text_gate("telegram_send_message", args, "a send")) == (None, True)
    blank = {**args, "text": "Ольга, созвон в [время]"}
    reason, _ = asyncio.run(Session()._final_text_gate("telegram_send_message", blank, "a send"))
    assert reason and "blanks" in reason


def test_a_permission_is_the_one_exception_to_a_standing_agents_ban(tmp_path, monkeypatch):
    from app import pseudo_tab, standing_agents
    from app.action_registry import ActionRegistry
    from app.chat_session_mixins.permission_guard import PermissionGuardMixin
    from app.plugins import voice_api

    ws = str(tmp_path)

    class Agent(PermissionGuardMixin):
        def __init__(self):
            self.tab_id, self.workspace_dir, self.approval_bridge_tab_id = "1-bg-sa-x", ws, "1"
            self.pending_unapproved_action, self.action_registry = None, ActionRegistry()

        def _narration_task(self):
            return "round"

        def _dialogue_with_note(self, extra):
            return extra or ""

        def _persist_action_state(self):
            pass

    async def summarize(*a, **k):
        return "a send"

    async def identify(*a, **k):
        return None

    async def covering_id(permissions, send):
        return next(iter(permissions)) if permissions else None

    monkeypatch.setattr(voice_api, "summarize_action", summarize)
    monkeypatch.setattr(voice_api, "_identify_pending_action_locally", identify)
    monkeypatch.setattr(judge, "covering_id", covering_id)
    monkeypatch.setattr(pseudo_tab, "is_pseudo_tab_id", lambda tab: True)
    monkeypatch.setattr(standing_agents, "is_agent_activity", lambda activity: True)
    args = {"chat": "177", "text": "Ольга, ссылка на созвон", "account": "owner"}
    reason = asyncio.run(Agent()._check_action_before_send("telegram_send_message", args))
    assert reason and "standing agent never sends" in reason                    # no permission: the ban holds
    _said(ws)
    sp.grant(ws, ["1"], WORDS, recipient="Olga")
    assert asyncio.run(Agent()._check_action_before_send("telegram_send_message", args)) is None
    blank = {**args, "text": "Ольга, созвон в [время]"}
    assert asyncio.run(Agent()._check_action_before_send("telegram_send_message", blank))
