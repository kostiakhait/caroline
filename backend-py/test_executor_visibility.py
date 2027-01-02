"""A tab whose executors (sub-agents, background tasks) work after her turn is over shows itself working
(PLAN-AKINAKES-AGENTS section 1, 2026-12-28). Run: python -m pytest test_executor_visibility.py -q"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import agent_registry
from app.chat_session import ChatSession


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def session(tmp_path):
    sent = []

    async def send(envelope):
        sent.append(envelope)

    s = ChatSession(tab_id="2", workspace_dir=str(tmp_path), send=send)
    s.sent = sent
    return s


def statuses(s):
    return [e for e in s.sent if e.get("type") == "status"]


def test_a_running_executor_makes_an_idle_tab_working_with_who_and_how_long(session, tmp_path):
    assert session._compute_public_status() == ("ready", "")
    agent_registry.register(str(tmp_path), "2", "t1", "Build the Mac package", "local_agent", None)
    state, reason = session._compute_public_status()
    assert state == "working"
    assert reason.startswith("Executor: Build the Mac package, ") and reason.endswith(" min")
    assert session._status_kind(state) == "executors"
    agent_registry.finish(str(tmp_path), "2", "t1")
    assert session._compute_public_status() == ("ready", "")


def test_her_own_turn_is_not_reported_as_executors(session, tmp_path):
    agent_registry.register(str(tmp_path), "2", "t1", "x", None, None)
    session._turn_pending = True
    state, reason = session._compute_public_status()
    assert (state, reason) == ("working", "")
    assert session._status_kind(state) != "executors"


def test_a_blocked_tab_stays_blocked_even_with_executors(session, tmp_path):
    agent_registry.register(str(tmp_path), "2", "t1", "x", None, None)
    session.conn_state = {"kind": "not_logged_in", "reason": "Sign in"}
    assert session._compute_public_status()[0] == "error"
    assert session._status_kind("error") == "not_logged_in"


def test_the_status_message_carries_the_kind_and_the_count(session, tmp_path):
    agent_registry.register(str(tmp_path), "2", "t1", "one", None, None)
    agent_registry.register(str(tmp_path), "2", "t2", "two", None, None)
    run(session._publish_status())
    last = statuses(session)[-1]
    assert last["state"] == "working" and last["kind"] == "executors" and last["executors"] == 2
    assert "(+1 more)" in last["reason"]


def test_executors_text_names_the_longest_running_and_counts_minutes():
    now = datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc)
    iso = lambda m: (now - timedelta(minutes=m)).isoformat().replace("+00:00", "Z")
    tasks = {"a": {"description": "newer", "launched_at": iso(3)}, "b": {"description": "older", "launched_at": iso(12)}}
    assert agent_registry.executors_text(tasks, now) == "Executor: older, 12 min (+1 more)"
    assert agent_registry.executors_text({}, now) == ""
    long = {"a": {"description": "x" * 100, "launched_at": iso(0)}}
    assert agent_registry.executors_text(long, now).startswith("Executor: " + "x" * 59 + "…")
    assert agent_registry.executors_text({"a": {"description": "", "launched_at": "bad"}}, now) == "Executor: background task"


# --- the narrator, after her turn is over -----------------------------------------------------------

from app.chat_session_mixins import narration_text
from app.plugins import voice_api


@pytest.fixture
def narrated(session, monkeypatch):
    calls = []

    async def comment(dialogue, language, **kw):
        calls.append(kw["activity"])
        return "Сборка всё ещё идёт."

    async def same_gender(text, gender, timeout=None):
        return text

    monkeypatch.setattr(voice_api, "generate_progress_comment", comment)
    monkeypatch.setattr(voice_api, "fix_gender", same_gender)
    session.conn_state = {"kind": "connected", "reason": None}
    session.headless = False
    session.calls = calls
    return session


def remarks(s):
    return [e for e in s.sent if e.get("isExecutorNarration")]


def test_the_narrator_says_what_the_executor_does_once_and_not_again_at_once(narrated, tmp_path):
    agent_registry.register(str(tmp_path), "2", "t1", "Build the Mac package", None, None)
    agent_registry.progress(str(tmp_path), "2", "t1", "Signing the app", "Bash")
    run(narrated._check_executor_narration())
    assert len(remarks(narrated)) == 1
    assert "Build the Mac package" in narrated.calls[0] and "Signing the app" in narrated.calls[0]
    run(narrated._check_executor_narration())             # within EXECUTOR_NARRATION_EVERY_S: silent
    assert len(remarks(narrated)) == 1
    assert narrated.pending_interim_notes[-1] == "Сборка всё ещё идёт."


def test_no_executor_or_her_own_turn_means_no_executor_remark(narrated, tmp_path):
    run(narrated._check_executor_narration())
    assert remarks(narrated) == []
    agent_registry.register(str(tmp_path), "2", "t1", "x", None, None)
    narrated._turn_pending = True
    run(narrated._check_executor_narration())
    assert remarks(narrated) == []


def test_nothing_new_waits_for_the_quiet_interval(narrated, tmp_path, monkeypatch):
    agent_registry.register(str(tmp_path), "2", "t1", "x", None, None)
    run(narrated._check_executor_narration())
    narrated._executor_narration_at -= narration_text.EXECUTOR_NARRATION_EVERY_S + 1
    narrated.last_visible_output_at = None
    run(narrated._check_executor_narration())
    assert len(remarks(narrated)) == 1                    # same facts, quiet interval not over
    agent_registry.progress(str(tmp_path), "2", "t1", "Uploading", None)
    run(narrated._check_executor_narration())
    assert len(remarks(narrated)) == 2                    # something new: said


def test_progress_is_written_only_when_it_changes(tmp_path):
    agent_registry.register(str(tmp_path), "2", "t1", "x", None, None)
    assert agent_registry.progress(str(tmp_path), "2", "t1", "step 1", "Bash") is True
    assert agent_registry.progress(str(tmp_path), "2", "t1", "step 1", "Bash") is False
    assert agent_registry.progress(str(tmp_path), "2", "nope", "step", None) is False


def test_on_a_turn_her_own_narrator_is_silent_on_the_executors_are_still_told_of(narrated, tmp_path):
    agent_registry.register(str(tmp_path), "2", "t1", "x", None, None)
    narrated._turn_pending, narrated.current_turn_suppress_narration = True, True
    run(narrated._check_executor_narration())
    assert len(remarks(narrated)) == 1
