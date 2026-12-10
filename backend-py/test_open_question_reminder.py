"""A waiting question never rides on another matter, and on its own comes at most once per interval."""

import asyncio
import json
import time

from app import dialogue_log, notification_policy, open_questions
from app.microagents import reply_repeat_check as check

ASK = "Shall I send the letter? Say yes."
REMINDER = "Still waiting for your yes about the letter."


def _judge(monkeypatch):
    async def reminders(earlier, asked, paragraphs):
        known = ASK in earlier or REMINDER in earlier
        return [n for n, p in enumerate(paragraphs, 1) if known and "Still waiting" in p]

    monkeypatch.setattr(open_questions, "reminder_paragraphs", reminders)


def _run(ws, text, asked=""):
    return asyncio.run(open_questions.without_repeated_reminders(ws, "1", text, asked))


def _shown(ws, text, hours_ago=0.0):
    entry = {"ms": int((time.time() - hours_ago * 3600) * 1000), "role": "assistant", "kind": "shown", "text": text}
    with open(dialogue_log.log_path(ws, "1"), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def test_a_reminder_is_cut_from_a_message_on_another_matter(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch)
    _shown(ws, ASK, hours_ago=5)
    assert _run(ws, "A new message came.\n\n" + REMINDER) == "A new message came."


def test_on_its_own_it_comes_once_per_interval(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch)
    _shown(ws, ASK, hours_ago=1)
    assert _run(ws, REMINDER) == ""
    notification_policy.set_question_reminder_minutes(ws, 30)
    assert _run(ws, REMINDER) == REMINDER


def test_the_answer_to_the_user_is_never_dropped(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch)
    _shown(ws, ASK)
    assert _run(ws, REMINDER + "\n\n" + REMINDER, asked="what is pending") == REMINDER + "\n\n" + REMINDER
    assert _run(ws, REMINDER, asked="hello") == REMINDER


def test_a_first_question_and_a_judge_of_bad_numbers(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _judge(monkeypatch)
    assert _run(ws, REMINDER) == REMINDER    # nothing was shown before
    assert check.verify_questions({"paragraphs": ["a"]}, {"reminders": [1]}) is None
    assert check.verify_questions({"paragraphs": ["a"]}, {"reminders": [2]})
    assert "[1] a" in check.prompt_questions({"earlier": "e", "asked": "", "paragraphs": ["a"]}, None)


def test_the_question_under_a_new_draft_is_never_cut(tmp_path, monkeypatch):
    """2026-12-10: "Send it in your name?" under a letter shown for the first time was cut out as a reminder."""
    ws = str(tmp_path)

    async def everything(earlier, asked, paragraphs):    # a judge that wrongly calls every question a reminder
        return [n for n, p in enumerate(paragraphs, 1) if p.rstrip().endswith("?")]

    monkeypatch.setattr(open_questions, "reminder_paragraphs", everything)
    _shown(ws, ASK, hours_ago=1)
    draft = "The letter:\n\n> Dear Anna,\n> I will bring the kids tomorrow morning.\n\nShall I send it in your name?"
    assert _run(ws, draft) == draft                      # new draft: the question is asked for the first time
    _shown(ws, draft)
    assert _run(ws, draft) != draft                      # the same draft again: judged as before
