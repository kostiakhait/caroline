"""Every line of the dialogue belongs to a matter, a message of several tasks becomes several turns, and nothing of the
owner's task (words, files) is lost to a restart or a stopped turn (2026-12-01). No model, no network.
Run: python -m pytest test_matter_tracks.py -q"""

import asyncio
import json

from app import dialogue_log, durability, memory_advisor, turn_matter
from app.microagents import track_route as tr

TELEGRAM_NOTE = ('\u2063[[caroline-internal-turn]]\u2063[New Telegram DM in the owner\'s Telegram account, from "Dmitrii '
                 'Magarill" (sender: id=1, kind=user, username=@m):\n(no caption)\nAttached: photo.')


def _route(monkeypatch, ws, verdict, seen=None):
    monkeypatch.setattr("app.workspace_dir.WORKSPACE_DIR", ws)

    async def fake(agent, module, payload):
        if seen is not None:
            seen.append(payload)
        return {"status": "ok", "output": verdict}

    monkeypatch.setattr("app.plugins.voice_api._run_local_microagent", fake)


def test_a_report_on_an_incoming_message_is_a_matter_of_its_own():
    track, matter = turn_matter.of_internal(TELEGRAM_NOTE)
    assert track.startswith("incoming:") and matter == 'New Telegram DM in the owner\'s Telegram account, from "Dmitrii Magarill"'
    assert turn_matter.of_internal("[A digest of messages that arrived since the last one.]")[0] == "incoming:digest"
    assert turn_matter.of_internal("\u23f0 Reminder due: call Anita")[0].startswith("internal:")


def test_the_log_files_each_line_under_its_matter(tmp_path):
    ws, tab = str(tmp_path), "m1"
    dialogue_log.append(ws, tab, dialogue_log.USER, "Invite him to a conference\n[attached files: C:/u/letter.png]")
    dialogue_log.set_current_matter(tab, *turn_matter.of_internal(TELEGRAM_NOTE))
    dialogue_log.append(ws, tab, dialogue_log.ASSISTANT, "Two new messages from Dmitrii. Download the log?")
    dialogue_log.tag_new_user_messages(ws, tab, "new:the conference invitation", "the conference invitation")
    dialogue_log.append(ws, tab, dialogue_log.ASSISTANT, "The invitation is sent.")
    entries = dialogue_log.read_entries(ws, tab)
    assert [e.get("matter") for e in entries] == [
        "the conference invitation", 'New Telegram DM in the owner\'s Telegram account, from "Dmitrii Magarill"',
        "the conference invitation"]
    lines = dialogue_log.recent_lines(ws, tab, 10)
    assert "a report on an incoming message, not a request of the user" in lines[1]
    assert lines[0].startswith("User [matter: the conference invitation]")
    own = dialogue_log.owner_messages_of(ws, tab, "new:the conference invitation")
    assert len(own) == 1 and "letter.png" in own[0]["text"]
    assert all(e.get("role") != dialogue_log.META for e in entries)   # the tags never show as messages


def test_a_go_ahead_after_a_report_goes_to_the_owners_task_with_its_files(tmp_path, monkeypatch):
    """The live case: the task with a screenshot, a report on someone else's Telegram ending with an offer, then "Делай".
    The router names the earlier messages of the task; the engine gets them with the file, and they are filed under it."""
    ws, tab = str(tmp_path), "m2"
    dialogue_log._untagged_user_ms.pop(tab, None)
    dialogue_log.append(ws, tab, dialogue_log.USER, "Make him a conference invitation\n[attached files: C:/u/letter.png]")
    dialogue_log._untagged_user_ms.pop(tab, None)            # an earlier process: its messages are not "new" any more
    dialogue_log.set_current_matter(tab, *turn_matter.of_internal(TELEGRAM_NOTE))
    dialogue_log.append(ws, tab, dialogue_log.ASSISTANT, "Dmitrii sent a log. Download it?")
    dialogue_log.append(ws, tab, dialogue_log.USER, "Делай")
    seen = []
    _route(monkeypatch, ws, {"parts": [{"text": "Делай", "track_id": "", "matter": "the conference invitation",
                                        "earlier": [1], "explicit": True, "importance": 0.8}]}, seen)
    block = asyncio.run(memory_advisor.route_block("Делай", [], tab))
    assert seen[0]["owner_messages"] == [seen[0]["owner_messages"][0]] and "letter.png" in seen[0]["owner_messages"][0]
    assert any("not a request of the user" in line for line in seen[0]["dialogue"])
    assert "C:/u/letter.png" in block and "take nothing from them" in block
    own = dialogue_log.owner_messages_of(ws, tab, "new:the conference invitation")
    assert [e["text"].split("\n")[0] for e in own] == ["Make him a conference invitation", "Делай"]
    dialogue_log.append(ws, tab, dialogue_log.ASSISTANT, "Done.")
    assert dialogue_log.read_entries(ws, tab)[-1]["matter"] == "the conference invitation"


def test_a_message_of_two_tasks_becomes_two_turns(tmp_path, monkeypatch):
    ws, tab = str(tmp_path), "m3"
    dialogue_log.append(ws, tab, dialogue_log.USER, "Answer Anita and check the vacancy")
    parts = [{"text": "Answer Anita", "track_id": "", "matter": "the letter to Anita", "earlier": [], "explicit": True, "importance": 0.7},
             {"text": "check the vacancy", "track_id": "", "matter": "the vacancy", "earlier": [], "explicit": True, "importance": 0.5}]
    seen = []
    _route(monkeypatch, ws, {"parts": parts}, seen)
    block = asyncio.run(memory_advisor.route_block("Answer Anita and check the vacancy", [], tab))
    assert 'This turn does ONLY this one: "Answer Anita"' in block
    queued = memory_advisor.take_split_parts(tab)
    assert [p["text"] for p in queued] == ["check the vacancy"] and not memory_advisor.take_split_parts(tab)
    # The queued part is not routed (or split) again: its matter is known.
    memory_advisor.hint_route(tab, "check the vacancy", queued[0])
    block = asyncio.run(memory_advisor.route_block("check the vacancy", [], tab))
    assert len(seen) == 1 and '"the vacancy"' in block and "ONLY this one" not in block


def test_the_split_parts_are_submitted_as_the_owners_own_turns():
    from app.chat_session_mixins.engine_lifecycle import EngineLifecycleMixin

    class S(EngineLifecycleMixin):
        tab_id, ended, turn_is_voice = "m4", False, False

        def __init__(self):
            self.submitted = []

        def submit(self, text, attachments, is_real_user=True, is_voice=False):
            self.submitted.append((text, is_real_user))

    memory_advisor._split_parts["m4"] = [{"text": "check the vacancy", "matter": "the vacancy", "track_id": ""}]
    s = S()
    s._queue_split_parts()
    assert s.submitted == [("check the vacancy", True)]
    assert ("m4", "check the vacancy") in memory_advisor._route_hints


def test_router_verdicts_with_parts_and_earlier_messages():
    given = {"tracks": [{"id": "a"}], "owner_messages": ["1", "2"]}
    one = {"text": "x", "track_id": "a", "matter": "m", "earlier": [2], "explicit": False, "importance": 0}
    assert tr.verify_track_route(given, {"parts": [one]}) is None
    assert tr.verify_track_route(given, {"parts": [{**one, "earlier": [3]}]})
    assert tr.verify_track_route(given, {"parts": [one, {**one, "text": ""}]})
    assert tr.verify_track_route(given, {"parts": []})
    assert tr.parts_of({"track_id": "a", "matter": "m"}) == [{"track_id": "a", "matter": "m"}]   # the old one-part shape
    assert "1. first" in tr.prompt_track_route({"message": "m", "owner_messages": ["first"]}, None)


def test_unanswered_messages_of_the_owner_accumulate_with_their_files(tmp_path):
    ws, tab = str(tmp_path), "m5"
    shot = {"name": "letter.png", "mimeType": "image/png", "dataBase64": "AAAA"}
    durability.save_pending_turn(ws, tab, "Make him an invitation", [shot])
    durability.save_pending_turn(ws, tab, "Make him an invitation", [shot])          # the same text saved again
    durability.save_pending_turn(ws, tab, "Act on the task with David", [])
    pending = durability.peek_pending_turn(ws, tab)
    assert pending.text == "Make him an invitation\n\nAct on the task with David" and pending.attachments == [shot]
    durability.clear_pending_turn(ws, tab)
    durability.save_pending_turn(ws, tab, "new task", [])
    assert durability.peek_pending_turn(ws, tab).text == "new task"


def test_a_message_joins_a_turn_waiting_for_its_replay(monkeypatch):
    """A turn stopped for the memory service waits to be replayed; the owner's next message no longer drops it."""
    from app.chat_session_mixins import turn_submission as ts

    class S(ts.TurnSubmissionMixin):
        tab_id, workspace_dir = "m6", ""

        def __init__(self):
            self._memory_replay = {"id": "t", "text": "Act on the task with David", "attachments": [{"name": "a.png"}], "is_voice": False}
            self._memory_replay_timer = None

        def _cancel_memory_replay(self):
            self._memory_replay = None

    started = []
    monkeypatch.setattr(ts.memory_turns, "start_turn", lambda tab, text, att, voice: started.append((text, att)))
    s = S()

    class Stop(Exception):
        pass

    def stop_here(*_a, **_k):
        raise Stop

    monkeypatch.setattr(ts, "load_chat_mode", stop_here)
    s._stop_note_pending = False
    s.pending_interim_notes = []
    s.funds_blocked_queued_turns = []
    monkeypatch.setattr(ts, "get_funds_exhausted_reason", lambda: None, raising=False)
    try:
        s.submit("Делай", [], is_real_user=True)
    except Stop:
        pass
    assert started == [("Act on the task with David\n\nДелай", [{"name": "a.png"}])]


class _StopTab:
    """The parts of a tab that Stop touches, between turns or during one."""

    def __init__(self, ws, tab, turn_pending=False, turn_started_ms=None):
        from app.chat_session_mixins.stop_control import StopControlMixin

        class T(StopControlMixin):
            pass

        t = T()
        t.workspace_dir, t.tab_id, t.turn_pending = ws, tab, turn_pending
        t.last_real_user_turn_started_at_ms = turn_started_ms
        t._narration_stop_epoch, t.queue, t.compaction_queued_turns = 0, [], []
        t.api_retry_timer = t.one_shot_followup_timer = None
        t.conn_state, t.client, t.small_model_active = {"kind": "connected"}, None, False
        t.funds_blocked_queued_turns = [{"text": "queued for money"}]
        t._cancel_memory_replay = lambda: None
        t._clear_api_retry_timer = lambda: None
        t._clear_one_shot_followup_timer = lambda: None
        t._kill_engine_process_tree = lambda why: 0
        t._small_model_task = None
        self.tab = t


def test_the_owners_stop_leaves_nothing_to_start_again_by_itself(tmp_path, monkeypatch):
    """2026-12-01, owner: "Нажатие кнопки STOP означает СТОП, повторный запуск этих же задач возможен только с указания
    владельца"."""
    import time as _time

    from app.plugins import scheduler_plugin as sp

    ws, tab = str(tmp_path), "s1"
    monkeypatch.setattr(sp, "_schedule_path", lambda: tmp_path / "schedule.json")
    monkeypatch.setattr(sp, "WORKSPACE_DIR", ws, raising=False)
    started = _time.time() * 1000 - 60_000
    from datetime import datetime, timedelta
    now = datetime.now().astimezone()
    sp._save_reminders([
        {"id": "own", "tabId": tab, "createdAtIso": now.isoformat(), "dueAtIso": (now + timedelta(hours=1)).isoformat(), "note": "check again"},
        {"id": "older", "tabId": tab, "createdAtIso": (now - timedelta(days=1)).isoformat(), "dueAtIso": (now + timedelta(hours=1)).isoformat(), "note": "owner asked"},
        {"id": "daily", "tabId": tab, "createdAtIso": now.isoformat(), "cron": "0 0 9 * * *", "note": "mail sweep"},
    ])
    durability.save_pending_turn(ws, tab, "the stopped task", [])
    (tmp_path / f"pending-operations-{tab}.json").write_text("{}", encoding="utf-8")
    memory_advisor._split_parts[tab] = [{"text": "second task"}]
    t = _StopTab(ws, tab, turn_pending=True, turn_started_ms=started).tab
    monkeypatch.setattr(t, "_force_stop_client", lambda: None, raising=False)
    t.stop()
    assert durability.peek_pending_turn(ws, tab) is None
    assert not (tmp_path / f"pending-operations-{tab}.json").exists()
    assert t.funds_blocked_queued_turns == [] and not memory_advisor.take_split_parts(tab)
    assert [r["id"] for r in sp._load_reminders()] == ["older", "daily"]


def test_carolines_own_stop_keeps_the_turn_to_start_again(tmp_path):
    ws, tab = str(tmp_path), "s2"
    durability.save_pending_turn(ws, tab, "a task stopped for the memory service", [])
    t = _StopTab(ws, tab).tab
    t.stop(by_owner=False)
    assert durability.peek_pending_turn(ws, tab).text == "a task stopped for the memory service"
    assert t.funds_blocked_queued_turns
