"""A send waits for the answer to the question she asked about it, and only a clear go to the shown draft approves it
(2026-12-02, app/microagents/send_approval.py). Run: python -m pytest test_send_approval.py -q"""

import asyncio

import pytest

from app import dialogue_log
from app import own_identity_gate as gate
from app.chat_session import ChatSession
from app.microagents import question_already_answered as qaa
from app.microagents import send_approval as sa
from app.plugins import voice_api


def run(coro):
    return asyncio.run(coro)


ARGS = {"address": "me@example.org", "to": "a@example.org", "body": "Hello"}


@pytest.fixture
def session(tmp_path):
    async def send(envelope):
        return None

    return ChatSession(tab_id="2", workspace_dir=str(tmp_path), send=send)


def _say(session, role, text, kind=None):
    dialogue_log.append(session.workspace_dir, "2", role, text, *([kind] if kind else []))


def _judge(monkeypatch, asked):
    seen = []

    async def check(messages, call):
        seen.append((messages, call))
        return asked

    monkeypatch.setattr(voice_api, "check_asked_about_send", check)
    return seen


def test_an_unanswered_question_about_the_send_holds_it_under_any_identity(session, monkeypatch):
    seen = _judge(monkeypatch, True)
    _say(session, dialogue_log.USER, "that is not a rule")
    _say(session, dialogue_log.ASSISTANT, "Shall I send a second letter from my own address?", dialogue_log.SHOWN)
    reason = run(session._check_action_before_send("email_send", ARGS))
    assert reason and "not answered" in reason
    assert seen[0][0] == ["Shall I send a second letter from my own address?"] and "to: a@example.org" in seen[0][1]


def test_her_own_send_is_never_held_by_an_unanswered_question(session, monkeypatch):
    # 2026-12-24: her own reply to Olga was held over her earlier question about another message, and she asked the
    # owner for leave to send from her own account.
    seen = _judge(monkeypatch, True)
    _say(session, dialogue_log.ASSISTANT, "Send the text to Olga now or wait for the result?", dialogue_log.SHOWN)
    args = {"chat": "177714379", "text": "Got both sides, thank you.", "account": "self"}
    assert run(session._check_action_before_send("telegram_send_message", args)) is None and not seen


def test_the_hold_tells_her_not_to_ask_again_nor_to_report_a_failed_send(session, monkeypatch):
    _judge(monkeypatch, True)
    _say(session, dialogue_log.ASSISTANT, "Shall I send it?", dialogue_log.SHOWN)
    reason = run(session._unanswered_question_reason("email_send", ARGS))
    assert "already on the user's screen" in reason and "never tell the user" in reason
    assert "tell the user it has not gone yet" not in reason


def test_the_judge_is_told_another_message_to_the_same_person_is_not_this_send():
    prompt = sa.prompt_asked({"messages": ["Send the request to Olga?"], "call": "c"}, None)
    assert "Another message to the same person is not it" in prompt


def test_after_the_users_reply_nothing_is_held_and_no_model_is_asked(session, monkeypatch):
    seen = _judge(monkeypatch, True)
    _say(session, dialogue_log.ASSISTANT, "Shall I send it?", dialogue_log.SHOWN)
    _say(session, dialogue_log.USER, "yes")
    assert run(session._unanswered_question_reason("email_send", ARGS)) is None and not seen


def test_a_question_about_something_else_holds_nothing(session, monkeypatch):
    _judge(monkeypatch, False)
    _say(session, dialogue_log.ASSISTANT, "Which city next?", dialogue_log.SHOWN)
    assert run(session._unanswered_question_reason("email_send", ARGS)) is None


def test_a_withheld_question_was_never_asked(session):
    _say(session, dialogue_log.ASSISTANT, "Shall I send it?", dialogue_log.WITHHELD)
    assert gate.unanswered_questions(dialogue_log.read_entries(session.workspace_dir, "2")) == []


@pytest.mark.parametrize("decision,words,approved", [
    ("yes", "send it", True), ("changes", "add a copy to me", False), ("no", "", False), ("unclear", "", False),
])
def test_only_a_clear_yes_approves_the_shown_draft(monkeypatch, decision, words, approved):
    async def fake(name, module, agent_input):
        return {"status": "ok", "output": {"decision": decision, "words": words, "changes": ""}}

    monkeypatch.setattr(voice_api, "_run_local_microagent", fake)
    assert run(voice_api.check_shown_approval("draft", ["send it"], "tool: email_send")) is approved


def test_no_verdict_neither_approves_nor_releases(monkeypatch):
    async def broken(name, module, agent_input):
        return None

    monkeypatch.setattr(voice_api, "_run_local_microagent", broken)
    assert run(voice_api.check_shown_approval("draft", ["send it"], "c")) is False
    assert run(voice_api.check_asked_about_send(["Shall I?"], "c")) is True


def test_a_yes_needs_the_users_own_words():
    given = {"answers": ["no, from your name"]}
    assert sa.verify_shown(given, {"decision": "yes", "words": "send it", "changes": ""})
    assert sa.verify_shown(given, {"decision": "changes", "words": "", "changes": "sender"}) is None


def test_a_request_for_approval_is_never_cut_as_already_answered(session, monkeypatch):
    assert qaa.unconfirmed_reason({"kind": "approval", "question": "Shall I?", "user_answer": "x"}, "Shall I?", "x")
    asked = []

    async def check(text, dialogue):
        asked.append(text)
        return {"already_answered": True, "answer": "a", "question": text}

    monkeypatch.setattr(voice_api, "check_question_already_answered", check)
    session.pending_unapproved_action = "resending is not approved"
    assert run(session._check_question_already_answered("Shall I send it again?")) is None and not asked


def test_a_yes_with_a_change_asked_for_is_no_approval(monkeypatch):
    async def fake(name, module, agent_input):
        return {"status": "ok", "output": {"decision": "yes", "words": "yes", "changes": "add me in copy"}}

    monkeypatch.setattr(voice_api, "_run_local_microagent", fake)
    assert run(voice_api.check_shown_approval("draft", ["yes, add me in copy"], "c")) is False


def test_a_draft_waiting_for_its_answer_is_held_without_a_model(session, monkeypatch):
    seen = _judge(monkeypatch, False)
    _say(session, dialogue_log.ASSISTANT, "> Hello" + chr(10) + chr(10) + "Send it like this?", dialogue_log.SHOWN)
    assert run(session._unanswered_question_reason("email_send", ARGS)) and not seen


def _judge_shown(monkeypatch, approved):
    seen = []

    async def check(shown, answers, call, exchange=None):
        seen.append(answers)
        return approved

    monkeypatch.setattr(voice_api, "check_shown_approval", check)
    return seen


def _approved_then_asked_again(session):
    _say(session, dialogue_log.ASSISTANT, "The text:\n\n> Hello", dialogue_log.SHOWN)
    _say(session, dialogue_log.USER, "send it")
    for complaint in ("why not?", "what do you mean?", "it is open in front of me"):
        _say(session, dialogue_log.USER, complaint)
    _say(session, dialogue_log.ASSISTANT, "How shall I send it?", dialogue_log.SHOWN)


def test_asking_again_does_not_take_back_a_yes_to_the_same_text(session, monkeypatch):
    _judge(monkeypatch, True)
    seen = _judge_shown(monkeypatch, True)
    _approved_then_asked_again(session)
    assert run(session._unanswered_question_reason("email_send", ARGS)) is None
    assert seen[0][0] == "send it"


def test_without_a_yes_to_that_text_the_question_still_holds(session, monkeypatch):
    _judge(monkeypatch, True)
    _judge_shown(monkeypatch, False)
    _approved_then_asked_again(session)
    assert "not answered" in run(session._unanswered_question_reason("email_send", ARGS))


def test_a_text_never_shown_is_held_without_asking_about_a_yes(session, monkeypatch):
    _judge(monkeypatch, True)
    seen = _judge_shown(monkeypatch, True)
    _say(session, dialogue_log.ASSISTANT, "Shall I send a second letter?", dialogue_log.SHOWN)
    assert run(session._unanswered_question_reason("email_send", ARGS)) and not seen


def test_the_judge_sees_the_question_the_owner_answered(session, monkeypatch):
    """2026-12-17: "Send from <number>" answered her own question, which the judge was not shown."""
    seen = []

    async def fake(name, module, agent_input):
        seen.append(agent_input)
        return {"status": "ok", "output": {"decision": "yes", "words": "Send from 222", "changes": ""}}

    monkeypatch.setattr(voice_api, "_run_local_microagent", fake)
    _say(session, dialogue_log.USER, "write to him")
    _say(session, dialogue_log.ASSISTANT, "> Hello", dialogue_log.SHOWN)
    _say(session, dialogue_log.USER, "Yes, from 111 if possible")
    _say(session, dialogue_log.ASSISTANT, "111 is not connected. Or send from 222?", dialogue_log.SHOWN)
    _say(session, dialogue_log.ASSISTANT, "hidden thought", dialogue_log.WITHHELD)
    _say(session, dialogue_log.USER, "Send from 222")
    entries = dialogue_log.read_entries(session.workspace_dir, "2")
    assert run(session._said_yes_to_shown(entries, "companion_sms_send", {"to": "333", "text": "Hello", "fromNumber": "222"}))
    assert seen[0]["exchange"] == ["USER: Yes, from 111 if possible", "ASSISTANT: 111 is not connected. Or send from 222?",
                                   "USER: Send from 222"]
    assert seen[0]["answers"] == ["Yes, from 111 if possible", "Send from 222"]
    assert "Or send from 222?" in sa.prompt_shown(seen[0], None)


def test_a_go_with_a_copy_added_is_a_yes_when_the_call_carries_that_copy(monkeypatch):
    """22.12: "Yes, send it with a copy to <address>" was judged "changes", and the owner had to say yes again."""
    seen = []

    async def fake(name, module, agent_input):
        seen.append(agent_input)
        return {"status": "ok", "output": {"decision": "yes", "words": "Yes, send it with a copy to b@example.org",
                                           "addressing": "a copy to b@example.org", "changes": ""}}

    monkeypatch.setattr(voice_api, "_run_local_microagent", fake)
    call = "tool: email_send_reply\nto: a@example.org\ncc: b@example.org"
    assert run(voice_api.check_shown_approval("draft", ["Yes, send it with a copy to b@example.org"], call)) is True
    assert seen[0]["call"] == call
    assert sa.verify_shown({"answers": ["Yes, send it with a copy to b@example.org"]},
                           {"decision": "yes", "words": "Yes, send it with a copy to b@example.org",
                            "addressing": "a copy to b@example.org", "changes": ""}) is None


def test_the_judge_is_told_a_go_with_an_addressing_change_is_a_yes_and_a_text_change_is_not():
    prompt = sa.prompt_shown({"shown": "draft", "exchange": ["USER: yes, with a copy to b@example.org"], "call": "c"}, None)
    assert "change of the ADDRESSING in the same answer" in prompt and "`addressing`" in prompt
    assert "change the TEXT or the SUBJECT" in prompt and "has to be shown first" in prompt
    assert "the copy missing or to another address" in prompt
