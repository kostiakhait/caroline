"""The hang watchdog (chat_session_mixins/watchdog.py, _check_hang): a running tool call and a
message joining a running turn are not an "empty turn"; an interrupt tells the model it was
automatic, and why. Run: python -m pytest test_hang_watchdog.py -q"""

import asyncio
import time
from types import SimpleNamespace

import pytest
from claude_agent_sdk import AssistantMessage, ToolResultBlock, ToolUseBlock, UserMessage

from app import small_model_engine
from app.chat_session_mixins import watchdog
from app.chat_session_mixins.watchdog import WatchdogMixin


class Monitor:
    available = True
    last_cpu_percent = last_rss_delta = last_io_delta = 0

    def sample(self):
        return True

    def seconds_since_last_activity(self):
        return 0.0  # the process looks alive: only the empty-turn ceiling can fire


class Client:
    def __init__(self):
        self.interrupts = 0

    async def interrupt(self):
        self.interrupts += 1


class Tab(WatchdogMixin):
    def __init__(self, turn_age_s):
        self.tab_id, self.workspace_dir, self.ended = "hang-test", "ws", False
        self.turn_pending = True
        self.turn_pending_since = time.monotonic() - turn_age_s
        self.connecting_since = None
        self.has_seen_init = True
        self.turn_saw_any_visible_text = False
        self.turn_tool_outcomes = {}
        self.turn_action_log = []
        self._pending_tool_calls = {}
        self._open_tool_calls = {}
        self.turn_joined_running = False
        self.hang_count = 0
        self.hang_interrupted_at = None
        self.hang_interrupt_result_pending = False
        self.hang_interrupt_reason = None
        self.hang_interrupted_tool_name = None
        self.hang_interrupted_tool_elapsed_s = None
        self.last_activity = time.monotonic()
        self.last_tool_use_name = None
        self.last_tool_use_started_at = None
        self._process_activity_monitor = Monitor()
        self.client = Client()
        self.injected = []
        self.signed_out = False

    def _login_blocked(self):
        return self.signed_out

    def inject_own_note(self, text, *a, **k):   # her own notes (2026-12-29): the same, without the guard
        return self.inject_proactive(text)

    def inject_proactive(self, text, *a, **k):
        self.injected.append(text)
        return True


def check(monkeypatch, tab):
    monkeypatch.setattr(watchdog, "load_chat_mode", lambda *a: "claude")
    asyncio.run(tab._check_hang())


def test_an_empty_turn_is_interrupted_and_the_model_told_why(monkeypatch):
    tab = Tab(turn_age_s=95)
    check(monkeypatch, tab)
    assert tab.client.interrupts == 1
    assert len(tab.injected) == 1
    note = tab.injected[0]
    assert "NOT by the user" in note and "automatic execution control" in note
    assert "95s the turn produced no reply and no tool call" in note


def test_a_running_tool_call_is_not_an_empty_turn(monkeypatch):
    tab = Tab(turn_age_s=95)
    tab._track_tool_outcomes(AssistantMessage(
        content=[ToolUseBlock(id="t1", name="PowerShell", input={"command": "python get_answer.py"})], model="m",
    ))
    check(monkeypatch, tab)
    assert tab.client.interrupts == 0 and tab.injected == []


def test_a_finished_tool_call_no_longer_counts(monkeypatch):
    tab = Tab(turn_age_s=95)
    tab._track_tool_outcomes(AssistantMessage(content=[ToolUseBlock(id="t1", name="PowerShell", input={})], model="m"))
    tab._track_tool_outcomes(UserMessage(content=[ToolResultBlock(tool_use_id="t1", content="ok")]))
    assert tab._open_tool_calls == {}


def test_a_message_joining_a_running_turn_is_not_an_empty_turn(monkeypatch):
    tab = Tab(turn_age_s=95)
    tab.turn_joined_running = True
    check(monkeypatch, tab)
    assert tab.client.interrupts == 0 and tab.injected == []


def test_the_reason_names_the_stopped_tool_call(monkeypatch):
    tab = Tab(turn_age_s=16 * 60)  # past the absolute ceiling, which still applies with a tool running
    tab._open_tool_calls["t1"] = ("PowerShell", time.monotonic() - 600)
    check(monkeypatch, tab)
    note = tab.injected[0]
    assert "past the 900s limit for one turn" in note
    assert "'PowerShell' had been running 600s and was stopped" in note


def test_the_game_constructor_has_no_limit_for_one_turn(monkeypatch):
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", "1")
    tab = Tab(turn_age_s=3 * 3600)
    tab._track_tool_outcomes(AssistantMessage(
        content=[ToolUseBlock(id="t1", name="mcp__caroline-ferret-editor__viewer_restart", input={})], model="m",
    ))
    check(monkeypatch, tab)
    assert tab.client.interrupts == 0 and tab.injected == []


def test_the_game_constructor_still_interrupts_an_empty_turn(monkeypatch):
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", "1")
    tab = Tab(turn_age_s=95)
    check(monkeypatch, tab)
    assert tab.client.interrupts == 1


@pytest.mark.parametrize("editor, finishes", [("1", True), ("0", False)])
def test_the_sw_mode_limit_for_one_turn_is_off_only_in_the_game_constructor(monkeypatch, editor, finishes):
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", editor)
    monkeypatch.setattr(small_model_engine, "ABSOLUTE_TURN_TIMEOUT_S", 0)  # any turn is past it at the first look

    class SlowAI:
        def resolve_agentic(self):
            time.sleep(6)  # longer than one 5 s look of the attempt's watchdog
            return "done"

    attempt = small_model_engine._resolve_agentic_with_watchdog(SlowAI(), small_model_engine._TurnTracker())
    if finishes:
        assert asyncio.run(attempt) == "done"
    else:
        with pytest.raises(small_model_engine._TurnStalled) as stalled:
            asyncio.run(attempt)
        assert stalled.value.kind == "absolute"


def test_a_tab_that_waits_for_the_limit_never_hangs_however_long_it_lasts(monkeypatch):
    from app import limit_pauses

    tab = Tab(turn_age_s=5 * 3600)
    tab.api_retry_timer = limit_pauses.LimitWait("claude", tab.tab_id, lambda: None, dialogue=True)
    check(monkeypatch, tab)
    tab.api_retry_timer.cancel()
    assert tab.client.interrupts == 0 and tab.injected == [] and tab.hang_count == 0


def test_after_the_wait_the_clocks_start_anew(tmp_path, monkeypatch):
    from app import limit_pauses, product_role, task_model
    from app.chat_session import ChatSession

    async def go():
        async def send(_envelope):
            pass

        s = ChatSession(tab_id="2", workspace_dir=str(tmp_path), send=send)
        monkeypatch.setattr(product_role, "self_resume_applies", lambda *_a: True)
        monkeypatch.setattr(task_model, "enabled", lambda _tab: True)
        notes = []
        monkeypatch.setattr(s, "inject_own_note", lambda text, *a, **k: notes.append(text))
        limit_pauses.activate()
        s.turn_pending = True
        s.turn_pending_since = time.monotonic() - 5 * 3600
        s._schedule_api_retry("rate_limit_rejected:test", False)
        assert s._waits_for_limit()
        s.api_retry_timer.go()
        assert notes and not s._waits_for_limit() and time.monotonic() - s.turn_pending_since < 5
    asyncio.run(go())
    limit_pauses.reset_for_tests()


def failed(monkeypatch, *, pending, switch=None):
    """_handle_failure on a tab whose engine process has ended: (the notes it put in with their arguments, the tab)."""
    monkeypatch.setattr(watchdog, "load_chat_mode", lambda *a: "claude")
    monkeypatch.setattr(watchdog.sw_codex, "small_model", lambda mode: False)
    monkeypatch.setattr(watchdog, "current_language_name", lambda *a: "Russian")
    monkeypatch.setattr(watchdog, "refresh_language_in_background", lambda *a: None)
    tab = Tab(5)
    tab.turn_pending = pending
    tab.forced_compaction_result_pending = False
    tab.restart_engine_switch = switch
    tab.restart_timestamps = []
    tab.pending_user_text = None
    tab.last_saved_session_id = None
    tab.states, notes = [], []
    tab._clear_mcp_reconnect_timers = lambda: None
    tab._set_conn_state = lambda kind, *a, **k: tab.states.append(kind)
    tab.inject_own_note = lambda text, **k: notes.append(k)
    asyncio.run(tab._handle_failure(RuntimeError("codex process ended unexpectedly")))
    return notes, tab


def test_an_idle_tab_whose_process_ended_gets_no_turn(monkeypatch):
    notes, tab = failed(monkeypatch, pending=False)
    assert notes == [] and tab.states == ["connected"]


def test_a_broken_turn_goes_on_as_before(monkeypatch):
    notes, tab = failed(monkeypatch, pending=True)
    assert notes == [{}] and tab.states == ["restarting"]


def test_an_engine_switch_on_an_idle_tab_has_no_narrator(monkeypatch):
    notes, _tab = failed(monkeypatch, pending=False, switch=("claude", "openai"))
    assert notes == [{"suppress_narration": True}]


def test_a_tab_that_waits_for_the_sign_in_never_hangs(monkeypatch):
    """2027-01-02, live: interrupted after 90 s and restarted every 111 s in every tab, though only a sign-in helps."""
    tab = Tab(4000)
    tab.signed_out = True
    check(monkeypatch, tab)
    assert tab.client.interrupts == 0 and tab.injected == [] and tab.hang_count == 0
