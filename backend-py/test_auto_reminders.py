"""Events found by themselves, into the owner's calendar (app/auto_reminders.py, microagents/reminder_extract.py). Run: python -m pytest test_auto_reminders.py -q"""

import asyncio

from app import auto_reminders as ar
from app.microagents import reminder_extract as rx

NOW = "2026-11-20T11:00-05:00"
TEXT = "Hello, I can see you on Friday November 20 at 1 PM at my office, please confirm."


def test_an_unanswered_extraction_is_tried_again_then_given_up(tmp_path, monkeypatch):
    """2026-11-23: the text's hash was remembered before the extraction, so one failed call lost its reminders."""
    calls = []

    async def no_answer(text, source, context=""):
        calls.append(text)
        return None

    async def answered(text, source, context=""):
        calls.append(text)
        return []

    monkeypatch.setattr(ar, "_failures", {})
    monkeypatch.setattr(ar, "_extract", no_answer)
    for _ in range(ar.MAX_EXTRACT_FAILURES + 2):
        assert asyncio.run(ar.consider(TEXT, "a letter", None, workspace_dir=str(tmp_path))) == 0
    assert len(calls) == ar.MAX_EXTRACT_FAILURES and ar.already_seen(str(tmp_path), TEXT)   # tried, then given up
    other = TEXT + " See you."
    monkeypatch.setattr(ar, "_extract", answered)
    asyncio.run(ar.consider(other, "a letter", None, workspace_dir=str(tmp_path)))
    asyncio.run(ar.consider(other, "a letter", None, workspace_dir=str(tmp_path)))
    assert calls.count(other) == 1                                                          # an answer, even "none", is final


def test_a_text_is_looked_at_once(tmp_path):
    assert ar.first_time(str(tmp_path), TEXT)
    assert not ar.first_time(str(tmp_path), "  " + TEXT.replace(" ", "  "))   # same words, other spacing
    assert ar.first_time(str(tmp_path), TEXT + " Thanks")


def test_machine_text_and_scraps_are_skipped():
    assert not ar.worth_looking_at("⏰ Reminder due (x): something something something")
    assert not ar.worth_looking_at("ok")
    assert ar.worth_looking_at(TEXT)


def test_verify_wants_a_future_start_with_an_offset_or_a_date():
    ok = {"note": "Session with Anita at 1 PM", "start_iso": "2026-11-20T13:00:00-05:00", "all_day": False, "event": "Fri 1 PM"}
    inp = {"now": NOW}
    assert rx.verify_reminder_extract(inp, {"reminders": [ok]}) is None
    assert rx.verify_reminder_extract(inp, {"reminders": []}) is None
    assert rx.verify_reminder_extract(inp, {"reminders": [{**ok, "start_iso": "2026-11-20T10:00:00-05:00"}]})   # past
    assert rx.verify_reminder_extract(inp, {"reminders": [{**ok, "start_iso": "2026-11-20T13:00:00"}]})        # no offset
    assert rx.verify_reminder_extract(inp, {"reminders": [ok] * 4})
    deadline = {"note": "Visa form due", "start_iso": "2026-12-01", "all_day": True, "event": "1 Dec"}
    assert rx.verify_reminder_extract(inp, {"reminders": [deadline]}) is None
    assert rx.verify_reminder_extract(inp, {"reminders": [{**deadline, "all_day": False}]})                     # a date is all-day
    assert rx.verify_reminder_extract(inp, {"reminders": [{**ok, "remind_at_iso": "2026-11-20T12:15:00"}]})    # no offset


def test_consider_puts_the_event_into_the_calendar_and_says_nothing(tmp_path, monkeypatch):
    from app import user_calendar

    async def fake_extract(text, source, context=""):
        return [{"note": "Session with Anita at 1 PM", "start_iso": "2026-11-20T13:00:00-05:00", "all_day": False,
                 "location": "Anita's office", "remind_at_iso": "2026-11-20T12:15:00-05:00", "event": "Fri 1 PM"}]

    async def no_advice(note, schedule, pending):
        return None

    monkeypatch.setattr(ar, "_extract", fake_extract)
    monkeypatch.setattr("app.plugins.scheduler_plugin._advise", no_advice)
    assert not hasattr(ar, "_notice")                                                 # the owner is told nothing
    assert asyncio.run(ar.consider(TEXT, "a letter", "1", workspace_dir=str(tmp_path))) == 1
    (event,) = user_calendar.all_events(str(tmp_path))
    assert event["title"] == "Session with Anita at 1 PM" and event["location"] == "Anita's office"
    assert event["source"] == "letter" and event["alarms"] == [45]
    assert asyncio.run(ar.consider(TEXT, "a letter", "1", workspace_dir=str(tmp_path))) == 0     # the same text is not judged twice
    assert len(user_calendar.all_events(str(tmp_path))) == 1


def test_an_event_already_in_the_calendar_is_not_stored_twice(tmp_path, monkeypatch):
    from app import user_calendar

    async def fake_extract(text, source, context=""):
        return [{"note": "Session with Anita", "start_iso": "2026-11-20T13:00:00-05:00", "all_day": False, "event": "Fri 1 PM"}]

    async def no_advice(note, schedule, pending):
        return None

    monkeypatch.setattr(ar, "_extract", fake_extract)
    monkeypatch.setattr("app.plugins.scheduler_plugin._advise", no_advice)
    user_calendar.add(str(tmp_path), {"title": "Anita session", "start": "2026-11-20T13:00:00-05:00"})
    assert asyncio.run(ar.consider(TEXT, "a letter", "1", workspace_dir=str(tmp_path))) == 0
    assert len(user_calendar.all_events(str(tmp_path))) == 1


def test_the_same_thing_in_other_words_is_found_by_the_advisor(tmp_path, monkeypatch):
    from app import user_calendar

    async def fake_extract(text, source, context=""):
        return [{"note": "Therapy appointment", "start_iso": "2026-11-20T13:00:00-05:00", "all_day": False, "event": "Fri 1 PM"}]

    async def advisor(note, schedule, pending):
        return {"decision": "update", "id": pending[0]["id"]}

    monkeypatch.setattr(ar, "_extract", fake_extract)
    monkeypatch.setattr("app.plugins.scheduler_plugin._advise", advisor)
    user_calendar.add(str(tmp_path), {"title": "Сеанс у Аниты", "start": "2026-11-20T13:30:00-05:00"})
    assert asyncio.run(ar.consider(TEXT, "a letter", "1", workspace_dir=str(tmp_path))) == 0


def test_only_the_correspondents_words_are_judged():
    from app.untrusted_text import third_party_text

    nl = chr(10)
    note = ("[New Telegram DM in the owner's Telegram account, from Anna (chat_id=1):" + nl
            + third_party_text("See you Friday at 1 PM", "Anna") + nl + "Caroline considers this important: tell the owner now, remind him.]")
    only = ar.correspondence_of_note(note)
    assert "See you Friday at 1 PM" in only and "Caroline considers" not in only and "Anna" in only
    assert ar.correspondence_of_note("[New Slack DM: hello at 5 PM]") == "[New Slack DM: hello at 5 PM]"


def test_one_time_codes_and_sign_in_links_are_never_reminders():
    assert ar.is_credential({"note": "x", "one_time_credential": True})
    assert ar.is_credential({"note": "Reset the password at https://accounts.example.com/password/reset/123 before 3 AM"})
    assert ar.is_credential({"note": "Verify at https://x.example/verify?t=1"})
    assert not ar.is_credential({"note": "Court hearing on Tuesday, see https://court.example/case/5", "one_time_credential": False})


def test_a_credential_is_not_stored(tmp_path, monkeypatch):
    from app import user_calendar

    async def fake_extract(text, source, context=""):
        return [{"note": "Code 123456 expires in 5 minutes", "start_iso": "2026-11-20T12:15:00-05:00", "all_day": False,
                 "event": "e", "one_time_credential": True}]

    monkeypatch.setattr(ar, "_extract", fake_extract)
    assert asyncio.run(ar.consider(TEXT, "a letter", "1", workspace_dir=str(tmp_path))) == 0
    assert user_calendar.all_events(str(tmp_path)) == []


def test_the_owners_message_goes_with_the_dialogue_before_it(tmp_path, monkeypatch):
    from app import dialogue_log

    dialogue_log.append(str(tmp_path), "1", dialogue_log.ASSISTANT, "Report: the policy upload question is still open, deadline 5 December.")
    dialogue_log.append(str(tmp_path), "1", dialogue_log.USER, "Uploaded already. Check urgently, deadline 5 December.")
    seen = {}

    async def fake_extract(text, source, context=""):
        seen["context"] = context
        return []

    monkeypatch.setattr(ar, "_extract", fake_extract)
    assert asyncio.run(ar.consider("Uploaded already. Check urgently, deadline 5 December.", "owner", "1",
                                   workspace_dir=str(tmp_path), owners_message=True)) == 0
    assert "SECRETARY: Report: the policy upload question" in seen["context"]
    assert "Check urgently" not in seen["context"]   # the message itself is the TEXT, not its own context


def test_the_prompt_carries_the_rules_and_the_context():
    prompt = rx.prompt_reminder_extract({"text": "T", "source": "S", "now": NOW, "context": "OWNER: hi"}, None)
    assert "OWNER: hi" in prompt and "one_time_credential" in prompt and "order to do or check something now" in prompt
