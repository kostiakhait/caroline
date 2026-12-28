"""A file the shown draft names is covered by the owner's yes to that draft (2026-12-17), and the narrator does not
report a failed call that was made again since. Run: python -m pytest test_approved_draft_attachment.py -q"""
import asyncio

from app.chat_session import ChatSession
from app.chat_session_mixins import permission_guard as pg
from app.plugins import voice_api

DRAFT = "Черновик, архив во вложении:\n> Hi Nicole, I am attaching akinakes_illustrations_png.zip again.\nОтправлять?"
ARGS = {"text": "Hi Nicole, I am attaching akinakes_illustrations_png.zip again.", "attachments": ["C:/t/akinakes_illustrations_png.zip"]}


def session():
    s = ChatSession.__new__(ChatSession)
    s.tab_id, s.pending_is_real_user = "1", True
    s._narration_task = lambda: "send the illustrations again"
    s._gather_recent_dialogue_for_permission_guard = lambda: ""
    return s


def judge_asks(monkeypatch):
    asked = []

    async def judge(*a):
        asked.append(a)
        return {"decision": "ask_owner", "reason": "not asked for this file"}

    monkeypatch.setattr(voice_api, "judge_file_transfer_locally", judge)
    monkeypatch.setattr(pg, "file_transfers_in", lambda tool, args: [("send", p) for p in args.get("attachments", [])], raising=False)
    import app.file_facts as ff
    monkeypatch.setattr(ff, "file_transfers_in", lambda tool, args: [("send", p) for p in args.get("attachments", [])])
    monkeypatch.setattr(ff, "path_facts", lambda p: [])
    return asked


def test_the_file_of_an_approved_draft_goes(monkeypatch):
    asked = judge_asks(monkeypatch)
    s = session()
    from app import own_identity_gate as gate
    s._approved_sends = [("email_send_reply", gate.normalize(gate.body_of(ARGS)), DRAFT)]
    assert asyncio.run(s._check_file_transfer("email_send_reply", ARGS)) is None
    assert asked == []


def test_without_the_yes_or_with_another_file_the_judge_decides(monkeypatch):
    asked = judge_asks(monkeypatch)
    s = session()
    assert "Ask the owner" in asyncio.run(s._check_file_transfer("email_send_reply", ARGS))
    from app import own_identity_gate as gate
    other = {**ARGS, "attachments": ["C:/t/passwords.kdbx"]}
    s._approved_sends = [("email_send_reply", gate.normalize(gate.body_of(other)), DRAFT)]
    assert "Ask the owner" in asyncio.run(s._check_file_transfer("email_send_reply", other))
    assert len(asked) == 2


def test_a_retried_failure_is_not_narrated():
    s = ChatSession.__new__(ChatSession)
    s.small_model_active, s.tab_id, s._turn_last_visible_text = False, "1", ""
    s._pending_tool_calls = {"x": ("mcp__caroline-email__email_send_reply", "{...}")}
    s.turn_action_log = [("mcp__caroline-email__email_list_messages", "{}", False, "ok"),
                         ("mcp__caroline-email__email_send_reply", "{...}", True, "Blocked: confirm the file")]
    facts = s._narration_action_facts()
    assert "Blocked" not in facts and "email_send_reply started" in facts
    s._pending_tool_calls = {}
    assert "Blocked" in s._narration_action_facts()
