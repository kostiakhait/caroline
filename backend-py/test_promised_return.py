"""A promise of hers to come back to the work by herself is kept for certain, at the time her words named (owner's
order 2026-12-25). No model, no network.
Run: python -m pytest test_promised_return.py -q"""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.chat_session_mixins.dialogue_transcript import DialogueTranscriptMixin
from app.microagents import promised_return as pr
from app.plugins import scheduler_plugin as sp

SHOWN = "Браузер пока не отвечает. Через пару минут попробую снова и загружу AAB."


def _workspace(monkeypatch, tmp_path, reminders=()):
    monkeypatch.setattr(sp, "_schedule_path", lambda: tmp_path / "schedule.json")
    monkeypatch.setattr(sp, "remember_event", lambda *a, **k: None)
    monkeypatch.setattr(sp, "forget_event_by_reminder_id", lambda *a, **k: None)
    sp._save_reminders(list(reminders))


def _session(tab="2"):
    return SimpleNamespace(tab_id=tab, headless=False, _post_turn_checks_halted=False,
                           _gather_recent_dialogue_for_permission_guard=lambda: "")


def _verdict(monkeypatch, output, seen=None):
    async def fake(agent, module, payload):
        if seen is not None:
            seen.append(payload)
        return {"status": "ok", "output": output}

    monkeypatch.setattr("app.plugins.voice_api._run_local_microagent", fake)


def _at(minutes):
    return (datetime.now().astimezone() + timedelta(minutes=minutes)).replace(microsecond=0)


def test_a_promise_without_a_reminder_gets_one_at_the_promised_time(monkeypatch, tmp_path):
    _workspace(monkeypatch, tmp_path)
    due = _at(2)
    seen = []
    _verdict(monkeypatch, {"promises": True, "pointer": "Через пару минут попробую снова", "due_at_iso": due.isoformat(),
                           "note": "Загрузить AAB в Play Console", "covered_by": ""}, seen)
    asyncio.run(DialogueTranscriptMixin._keep_promised_return(_session(), SHOWN))
    [r] = sp._load_reminders()
    assert datetime.fromisoformat(r["dueAtIso"]) == due and r["tabId"] == "2" and r["eventType"] == "user"
    assert r["note"] == "Загрузить AAB в Play Console" and not r["fired"]
    assert seen[0]["final_text"] == SHOWN


def test_her_own_reminder_later_than_promised_is_brought_forward(monkeypatch, tmp_path):
    own = {"id": "r1", "dueAtIso": _at(13).isoformat(), "note": "Play Console", "fired": False, "tabId": "2", "cron": None}
    _workspace(monkeypatch, tmp_path, [own])
    due = _at(2)
    _verdict(monkeypatch, {"promises": True, "pointer": "Через пару минут попробую снова", "due_at_iso": due.isoformat(),
                           "note": "x", "covered_by": "r1"})
    asyncio.run(DialogueTranscriptMixin._keep_promised_return(_session("2-bg-abc"), SHOWN))
    [r] = sp._load_reminders()
    assert r["id"] == "r1" and datetime.fromisoformat(r["dueAtIso"]) == due and r["note"] == "Play Console"


def test_her_own_reminder_in_time_is_left_alone(monkeypatch, tmp_path):
    own = {"id": "r1", "dueAtIso": _at(1).isoformat(), "note": "Play Console", "fired": False, "tabId": "2", "cron": None}
    _workspace(monkeypatch, tmp_path, [own])
    _verdict(monkeypatch, {"promises": True, "pointer": "Через пару минут попробую снова", "due_at_iso": _at(2).isoformat(),
                           "note": "x", "covered_by": "r1"})
    asyncio.run(DialogueTranscriptMixin._keep_promised_return(_session(), SHOWN))
    assert sp._load_reminders() == [own]


def test_no_promise_and_a_stop_schedule_nothing(monkeypatch, tmp_path):
    _workspace(monkeypatch, tmp_path)
    _verdict(monkeypatch, {"promises": False, "pointer": "", "due_at_iso": "", "note": "", "covered_by": ""})
    asyncio.run(DialogueTranscriptMixin._keep_promised_return(_session(), SHOWN))
    stopped = _session()
    stopped._post_turn_checks_halted = True
    _verdict(monkeypatch, {"promises": True, "pointer": "Через пару минут попробую снова", "due_at_iso": _at(2).isoformat(),
                           "note": "x", "covered_by": ""})
    asyncio.run(DialogueTranscriptMixin._keep_promised_return(stopped, SHOWN))
    assert sp._load_reminders() == []


def test_a_reminder_of_another_tab_is_not_offered_as_cover(monkeypatch, tmp_path):
    _workspace(monkeypatch, tmp_path, [{"id": "t1", "dueAtIso": _at(5).isoformat(), "note": "n", "fired": False, "tabId": "1"}])
    seen = []
    _verdict(monkeypatch, {"promises": False, "pointer": "", "due_at_iso": "", "note": "", "covered_by": ""}, seen)
    asyncio.run(DialogueTranscriptMixin._keep_promised_return(_session("2"), SHOWN))
    assert seen[0]["reminders"] == []


def test_the_reading_must_rest_on_the_words_and_name_a_time():
    good = {"promises": True, "pointer": "Через пару минут попробую снова", "due_at_iso": _at(2).isoformat(), "note": "x", "covered_by": ""}
    payload = {"final_text": SHOWN, "reminders": [{"id": "r1"}]}
    assert pr.verify_promised_return(payload, good) is None
    assert pr.verify_promised_return(payload, {**good, "pointer": "попробую завтра"}) is not None
    assert pr.verify_promised_return(payload, {**good, "due_at_iso": "скоро"}) is not None
    assert pr.verify_promised_return(payload, {**good, "due_at_iso": "2026-12-25T02:00:00"}) is not None   # no offset
    assert pr.verify_promised_return(payload, {**good, "covered_by": "nope"}) is not None
    assert pr.verify_promised_return(payload, {**good, "covered_by": "r1"}) is None
    assert pr.verify_promised_return(payload, {"promises": False}) is None
    prompt = pr.prompt_promised_return({"now_iso": "2026-12-25T01:47:00+01:00", "final_text": SHOWN,
                                        "reminders": [{"id": "r1", "schedule": "once at x", "note": "n"}]}, None)
    assert "r1 | once at x | n" in prompt and SHOWN in prompt
