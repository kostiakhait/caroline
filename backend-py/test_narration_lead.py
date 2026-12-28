"""A progress remark is started ahead of the interval by how long making one took, so that it lands at the minute and not
a minute late (2026-12-28). Run: python -m pytest test_narration_lead.py -q"""
import asyncio
import time
from types import MethodType, SimpleNamespace

from app.chat_session_mixins import narration_text as nt


def _session(silent_for_s, lead_s=None):
    s = SimpleNamespace(
        ended=False, turn_pending=True, conn_state={"kind": "connected"}, headless=False, tab_id="5", workspace_dir="ws",
        current_turn_suppress_narration=False, pending_is_real_user=True, last_narration_failed_at=None,
        last_visible_output_at=time.monotonic() - silent_for_s, turn_narration_remarks=[], turn_pending_since=time.monotonic() - 300,
        _narration_stop_epoch=0,
    )
    if lead_s is not None:
        s._narration_lead_s = lead_s
    s._voice_narration_applies = lambda: False
    s._narration_task = lambda: "task"
    s._narration_action_facts = lambda: "Bash: ls"
    s._narration_turn_marker = lambda: 1
    return s


def _run(monkeypatch, session):
    calls = []

    async def generate(*a, **k):
        calls.append(1)
        return None   # a failed attempt: nothing is sent, the gate is what is tested

    import app.plugins.voice_api as va
    import app.owner_settings as os_
    import app.dialogue_log as dl
    monkeypatch.setattr(va, "generate_progress_comment", generate)
    monkeypatch.setattr(os_, "get", lambda ws, key: 60)
    monkeypatch.setattr(dl, "current_matter", lambda tab: ("", ""))
    monkeypatch.setattr(nt, "NARRATION_GENERATION_RETRY_ATTEMPTS", 1)
    asyncio.run(_mixin()._check_progress_narration(session))
    return len(calls)


def _mixin():
    for v in vars(nt).values():
        if isinstance(v, type) and hasattr(v, "_check_progress_narration"):
            return v
    raise AssertionError("no narration mixin")


def test_started_ahead_by_the_default_lead(monkeypatch):
    assert _run(monkeypatch, _session(45)) == 1      # 60 - 20 s default lead


def test_not_started_too_early(monkeypatch):
    assert _run(monkeypatch, _session(30)) == 0


def test_lead_follows_how_long_remarks_take(monkeypatch):
    assert _run(monkeypatch, _session(35, lead_s=28)) == 1
    assert _run(monkeypatch, _session(35, lead_s=10)) == 0


def test_lead_never_more_than_half_the_interval(monkeypatch):
    assert _run(monkeypatch, _session(25, lead_s=90)) == 0
    assert _run(monkeypatch, _session(31, lead_s=90)) == 1
