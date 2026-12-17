"""The action log kept by code, the threaded email reply, and the prompts of the checks that fought each other
(2026-10-26). Run: python -m pytest test_action_ledger_and_reply.py -q"""

import asyncio

import pytest

from app import action_ledger as al
from app import operations
from app import small_model_engine as sme
from app.microagents import delivery_completeness, question_already_answered


def run(coro):
    return asyncio.run(coro)


# --- the action log -----------------------------------------------------------------

def test_describe_and_fact_text_for_an_email():
    entry = al.describe("email_send", {"address": "me@x.org", "to": ["oksana@x.org"], "subject": "Re: Misha", "text": "Hello " * 200})
    assert entry["to"] == "oksana@x.org" and entry["from"] == "me@x.org" and len(entry["text"]) == al.MAX_TEXT_CHARS
    fact = al.fact_text({**entry, "when": "2026-10-26T08:52:08-04:00"})
    assert "DONE on 2026-10-26" in fact and "oksana@x.org" in fact and "not a draft" in fact and "Re: Misha" in fact


def test_append_recent_and_flush_addendum(tmp_path):
    ws = str(tmp_path)
    assert al.flush_addendum(ws) == ""
    al.append(ws, "1", "email_send", {"to": ["a@x.org"], "subject": "Hi", "text": "t"})
    al.append(ws, "1", "telegram_send_message", {"chat": "Bob", "text": "ok"})
    assert [e["tool"] for e in al.recent(ws)] == ["email_send", "telegram_send_message"]
    note = al.flush_addendum(ws)
    assert "SENT" in note and "a@x.org" in note and "Never save them as unsent" in note
    assert al.recent(ws, hours=0.0000001) == []
    (tmp_path / "action-ledger.jsonl").write_text("broken\n", encoding="utf-8")
    assert al.recent(ws) == []


def test_a_finished_send_is_recorded_and_saved_by_code(tmp_path, monkeypatch):
    monkeypatch.setattr(operations, "WORKSPACE_DIR", str(tmp_path))
    saved = []

    async def fake_save(text, tab_id):
        saved.append((text, tab_id))
        return True

    monkeypatch.setattr("app.plugins.memory_plugin.save_fact_from_code", fake_save)

    async def handler(args, report_progress):
        return {"text": "Sent"}

    async def go():
        env = await operations.dispatch("email", "email_send", handler, {"to": ["oksana@x.org"], "subject": "Hi", "text": "Body"})
        await asyncio.sleep(0.05)
        return env

    env = run(go())
    assert env["status"] == "done"
    assert [e["to"] for e in al.recent(str(tmp_path))] == ["oksana@x.org"]
    assert saved and "oksana@x.org" in saved[0][0]


def test_a_failed_send_is_not_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(operations, "WORKSPACE_DIR", str(tmp_path))

    async def handler(args, report_progress):
        raise RuntimeError("smtp down")

    run(operations.dispatch("email", "email_send", handler, {"to": ["a@x.org"], "subject": "Hi"}))
    assert al.recent(str(tmp_path)) == []


# --- the threaded reply -------------------------------------------------------------

ORIGINAL = {"subject": "Миша, терапия", "from": "Оксана <khait.oksan@gmail.com>", "to": "me@x.org, other@x.org",
            "cc": "third@x.org", "messageId": "<abc@mail>", "references": ["<root@mail>"]}


# --- the checks that fought each other ----------------------------------------------

def test_prompts_let_status_and_approval_messages_through():
    d = delivery_completeness.prompt_completeness({"final_text": "x", "recent_dialogue": "y"}, None)
    assert "STATUS" in d and "complete, even when a draft is being discussed" in d
    q = question_already_answered.prompt_already_answered({"final_text": "x", "recent_dialogue": "y"}, None)
    assert "request for APPROVAL" in q and "already_answered=false" in q


def test_ladder_verifier_sees_the_recent_dialogue_and_earlier_work():
    tracker = sme._TurnTracker()
    dialogue = "[t] User:\nsend it\n\n[t] Caroline:\nSent to Oksana."
    prompt = sme._build_verification_prompt(tracker, "I already sent it.", True, [], claude_attempt=True, recent_dialogue=dialogue)
    assert "RECENT DIALOGUE" in prompt and "Sent to Oksana." in prompt and "unless the RECENT DIALOGUE" in prompt
    assert "RECENT DIALOGUE" not in sme._build_verification_prompt(tracker, "x", True, [], claude_attempt=True)


def test_delivery_correction_has_a_cooldown():
    from app.chat_session_mixins import dialogue_transcript as dt

    assert dt.DELIVERY_CORRECTION_COOLDOWN_S >= 60


def test_checker_note_marks_sent_actions_for_the_delivery_check(tmp_path):
    ws = str(tmp_path)
    assert al.checker_note(ws) == ""
    al.append(ws, "1", "email_send", {"to": ["oksana@x.org"], "subject": "Re: Misha"})
    note = al.checker_note(ws)
    assert "ALREADY SENT" in note and "oksana@x.org" in note and "never lacks a 'draft to send'" in note


def test_system_prompt_clause_carries_what_went_out_for_days(tmp_path):
    ws = str(tmp_path)
    assert al.system_prompt_clause(ws) == ""
    al.append(ws, "1", "email_send_reply", {"address": "me@x.org", "to": "anita@x.org", "subject": "Re: Next steps",
                                           "text": "Tuesdays at 10 am work best for me."})
    clause = al.system_prompt_clause(ws)
    assert "anita@x.org" in clause and "Tuesdays at 10 am" in clause and "never ask the owner whether" in clause
    assert al.system_prompt_clause(ws, days=0.0000001) == ""
    al.append(ws, "1", "email_send", {"to": "b@x.org", "text": "x" * 500})
    assert "..." in al.system_prompt_clause(ws, text_chars=50)


def test_a_mail_from_someone_she_wrote_to_carries_what_she_sent(tmp_path):
    ws = str(tmp_path)
    al.append(ws, "1", "email_send_reply", {"to": "AFrohlich@lucydanielscenter.org", "subject": "Re: Next steps",
                                           "text": "Tuesdays at 10 am work best for me."})
    al.append(ws, "1", "email_send", {"to": "other@x.org", "subject": "Unrelated", "text": "nope"})
    by_sender = al.note_for_mail(ws, "Anita Frohlich <afrohlich@lucydanielscenter.org>", "Thank you")
    assert "Tuesdays at 10 am" in by_sender and "do not ask the owner whether he wrote it" in by_sender and "Unrelated" not in by_sender
    by_thread = al.note_for_mail(ws, "someone.else@y.org", "RE: Re: Next steps")
    assert "Tuesdays at 10 am" in by_thread
    assert al.note_for_mail(ws, "stranger@z.org", "Hello") == ""
    assert al.short_mark_for_mail(ws, "AFrohlich@lucydanielscenter.org", "x").startswith("you wrote to this sender/thread")
    assert al.short_mark_for_mail(ws, "stranger@z.org", "Hello") == ""
    assert al.note_for_mail(ws, None, None) == ""


def test_the_prompt_block_stays_short_and_points_to_the_rest(tmp_path):
    ws = str(tmp_path)
    for i in range(9):
        al.append(ws, "1", "email_send" if i % 2 else "telegram_send_message", {"to": f"p{i}@x.org", "subject": f"S{i}", "text": "t" * 400})
    clause = al.system_prompt_clause(ws)
    assert clause.count("\n- ") == 5 and "Sent folder" in clause and len(clause) < 2500


def test_a_delivery_complaint_must_quote_the_message_itself():
    message = "Ответ Peacock я не писала. Если нужен, покажу черновик от вашего имени."
    bad = {"complete": False, "missing": "the draft text for Peacock", "pointer": "Вот черновик ответа"}
    assert delivery_completeness.verify_completeness({"final_text": message}, bad) is not None
    assert delivery_completeness.verify_completeness({"final_text": message}, {**bad, "pointer": ""}) is not None
    good = {"complete": False, "missing": "no draft follows", "pointer": "покажу черновик"}
    assert delivery_completeness.verify_completeness({"final_text": message}, good) is None
    assert delivery_completeness.verify_completeness({"final_text": message}, {"complete": True, "missing": "", "pointer": ""}) is None


def test_the_completeness_prompt_calls_an_offer_and_a_confirmation_no_failure():
    prompt = delivery_completeness.prompt_completeness({"final_text": "x", "recent_dialogue": "y"}, None)
    assert "OFFER" in prompt and "confirmed, approved or sent" in prompt and '"pointer"' in prompt
