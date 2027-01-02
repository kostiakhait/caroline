"""The model ladder of a Claude tab (app/claude_ladder.py + chat_session_mixins/ladder.py).
Run: python -m pytest test_claude_ladder.py -q"""

import asyncio
from types import SimpleNamespace

import pytest

from app import claude_ladder as cl
from app import small_model_engine as sme
from app.chat_session_mixins.ladder import LadderMixin


def text_wire(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def tool_wire(call_id="t1"):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": "Bash", "input": {"c": 1}}]}}


def result_msg(text="answer", is_error=False):
    return SimpleNamespace(result=text, is_error=is_error, usage={"input_tokens": 3})


class FakeClient:
    def __init__(self, fail=False):
        self.models, self.fail = [], fail

    async def set_model(self, model):
        if self.fail:
            raise RuntimeError("no")
        self.models.append(model)


class Session(LadderMixin):
    """Just the parts of ChatSession the ladder touches."""

    def __init__(self, client=None):
        self.tab_id, self.workspace_dir, self.engine_kind = "t", "ws", "claude"
        self.client = client or FakeClient()
        self.queue, self.sent = [], []
        self._queue_event = asyncio.Event()
        self.turn_is_voice = False
        self.pending_is_real_user = True
        self.hang_interrupt_result_pending = self.ignore_next_result_recovery = False
        self.forced_compaction_result_pending = self.clear_tab_result_pending = False
        self.user_stop_requested = self._stop_killed_idle_engine = False
        self.real_user_turn_answered = False
        self.turn_saw_any_visible_text = False
        self.consecutive_narration_count = 0
        self.last_visible_output_at = 0
        self._turn_last_visible_text = ""

    async def send(self, envelope):
        self.sent.append(envelope)

    async def _translate_wire_visible_text(self, wire, must_show=False):
        self.must_show = must_show
        return wire


@pytest.fixture(autouse=True)
def no_override(monkeypatch):
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, provider: None)
    monkeypatch.delenv("CAROLINE_NO_LADDER", raising=False)
    monkeypatch.setattr("app.task_model.enabled", lambda tab_id: False)      # a held model: test_task_model.py


def verdicts(monkeypatch, *answers):
    calls = []
    queue = list(answers)

    async def fake(user_text, candidate, trace, can_escalate, tab_id, *extra, **kw):
        calls.append((user_text, candidate, list(trace), can_escalate))
        return queue.pop(0)

    monkeypatch.setattr(sme, "verify_claude_attempt", fake)
    return calls


def user_item(text="do it"):
    return {"message": {"type": "user", "message": {"role": "user", "content": [
        {"type": "text", "text": "[Sent: now]"}, {"type": "text", "text": text}]}, "parent_tool_use_id": None},
        "is_voice": False, "memory_advice_for": text}


def run(coro):
    return asyncio.run(coro)


def simple_item(text="do it", rung=0):
    """A real message the start-rung advice judged clearly simple and put on `rung`: the only way a turn goes below the
    model it is on (2026-12-31)."""
    from app import rung_advice

    item = user_item(text)

    async def advice():
        rung_advice.note_clearly_simple("t", True)
        return rung, "small talk"

    item["rung_advice_task"] = advice()
    return item


def advised_item(text="do it", rung=0, simple=False):
    from app import rung_advice

    item = user_item(text)

    async def advice():
        rung_advice.note_clearly_simple("t", simple)
        return rung, "advice"

    item["rung_advice_task"] = advice()
    return item


# --- pure parts ---------------------------------------------------------------

def test_user_text_skips_sent_line_and_markers():
    assert cl.user_text_of(user_item("hello")["message"]) == "hello"


def test_turn_trace_and_hold():
    turn = cl.LadderTurn(user_text="x")
    turn.observe(tool_wire("a"))
    turn.observe({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": "out"}]}})
    assert turn.trace and "Bash" in turn.trace[0] and "out" in turn.trace[0]
    assert turn.should_hold(text_wire("hi")) and not turn.should_hold(tool_wire())
    turn.next_rung("why")
    assert turn.model == "sonnet" and turn.trace == [] and not turn.is_top
    turn.next_rung("again")
    assert turn.is_top


def test_needs_verdict():
    turn = cl.LadderTurn(user_text="x")
    assert cl.needs_verdict(turn, "answer", False)
    assert not cl.needs_verdict(turn, "answer", True)
    assert not cl.needs_verdict(turn, "[[NO_UPDATE]]", False)
    turn.rung = 2
    assert not cl.needs_verdict(turn, "answer", False)


def test_ladder_enabled():
    assert cl.ladder_enabled(None, "claude")
    assert not cl.ladder_enabled("opus", "claude")
    assert cl.ladder_enabled(None, "openai")              # Codex climbs its own models (app/codex_rungs.py)
    assert not cl.ladder_enabled("some-model", "openai")
    assert not cl.ladder_enabled(None, "sw")
    assert not cl.ladder_enabled(None, "claude", False)


def test_read_verdict():
    assert sme.read_claude_attempt_verdict("OK", True) == ("done", "")
    assert sme.read_claude_attempt_verdict("", True) == ("done", "")
    action, note = sme.read_claude_attempt_verdict(f"{sme.ESCALATION_SENTINEL} missing the file", True)
    assert action == "up" and "missing" in note
    assert sme.read_claude_attempt_verdict(f"{sme.ESCALATION_SENTINEL} x", False)[0] == "done"


# --- the wiring ---------------------------------------------------------------

def test_a_new_session_starts_on_the_main_rung_and_done_flushes_held(monkeypatch):
    s = Session()
    verdicts(monkeypatch, ("done", ""))

    async def go():
        await s._ladder_before_yield(user_item())
        assert s.client.models == ["sonnet"]
        s._ladder_observe(text_wire("draft"))
        assert s._ladder_hold(text_wire("draft"))
        assert not s._ladder_hold(tool_wire())
        assert s.sent == []
        swallowed = await s._ladder_on_result(result_msg("draft"))
        return swallowed

    assert run(go()) is False
    assert [e["message"]["message"]["content"][0]["text"] for e in s.sent] == ["draft"]
    assert s._ladder.active is False


def test_up_swallows_result_switches_model_and_queues_continuation(monkeypatch):
    s = Session()
    calls = verdicts(monkeypatch, ("up", "file missing"), ("up", "still missing"), ("done", ""))

    async def go():
        await s._ladder_before_yield(simple_item())
        s._ladder_hold(text_wire("haiku draft"))
        assert await s._ladder_on_result(result_msg("haiku draft")) is True
        assert s.client.models == ["haiku", "sonnet"] and s.sent == [] and s._ladder.held == []
        cont = s.queue[0]
        assert cont["ladder_continuation"] and "file missing" in cont["message"]["message"]["content"][0]["text"]
        s.queue.pop(0)
        await s._ladder_before_yield(cont)           # the continuation does not restart the ladder
        assert s._ladder.model == "sonnet" and s.client.models == ["haiku", "sonnet"]
        s._ladder_hold(text_wire("sonnet draft"))
        assert await s._ladder_on_result(result_msg("sonnet draft")) is True
        assert s.client.models[-1] == "opus"
        s.queue.pop(0)
        assert s._ladder_hold(text_wire("opus answer")) is False   # the top rung is not held
        assert await s._ladder_on_result(result_msg("opus answer")) is False

    run(go())
    assert [c[3] for c in calls] == [True, True]       # the top rung is never judged
    assert s._ladder.escalations and not s._ladder.active


def test_error_result_and_silent_turn_are_not_judged(monkeypatch):
    s = Session()
    calls = verdicts(monkeypatch)

    async def go():
        await s._ladder_before_yield(user_item())
        assert await s._ladder_on_result(result_msg("boom", is_error=True)) is False
        await s._ladder_before_yield(user_item())
        s._ladder_hold(text_wire("[[NO_UPDATE]]"))
        assert await s._ladder_on_result(result_msg("[[NO_UPDATE]]")) is False

    run(go())
    assert calls == []


def test_fake_results_pass_through_untouched(monkeypatch):
    s = Session()
    calls = verdicts(monkeypatch)

    async def go():
        await s._ladder_before_yield(user_item())
        s.forced_compaction_result_pending = True
        assert await s._ladder_on_result(result_msg()) is False

    run(go())
    assert calls == [] and s._ladder.active


def test_pinned_model_or_other_engine_means_no_ladder(monkeypatch):
    s = Session()
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, p: "opus")
    run(s._ladder_before_yield(user_item()))
    assert s._ladder is None and s.client.models == []
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, p: None)
    monkeypatch.setenv("CAROLINE_NO_LADDER", "1")
    run(s._ladder_before_yield(user_item()))
    assert s._ladder is None


def test_set_model_failure_falls_back_to_no_ladder():
    s = Session(FakeClient(fail=True))
    run(s._ladder_before_yield(user_item()))
    assert s._ladder is None
    assert run(s._ladder_on_result(result_msg())) is False


def test_verifier_failure_means_done(monkeypatch):
    s = Session()

    async def boom(*a, **k):
        raise RuntimeError("verifier down")

    monkeypatch.setattr(sme, "verify_claude_attempt", boom)

    async def go():
        await s._ladder_before_yield(user_item())
        s._ladder_hold(text_wire("draft"))
        return await s._ladder_on_result(result_msg("draft"))

    assert run(go()) is False and len(s.sent) == 1


def test_reset_clears_state():
    s = Session()
    run(s._ladder_before_yield(user_item()))
    s._ladder_reset()
    assert s._ladder is None and s._ladder_model is None


def test_pinning_a_model_moves_a_client_the_ladder_had_switched(monkeypatch):
    s = Session()
    run(s._ladder_before_yield(user_item()))              # Auto: the ladder puts a new session on the main rung
    assert s.client.models == ["sonnet"]
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, p: "opus")
    run(s._ladder_before_yield(user_item()))              # the user picked Opus in Settings
    assert s._ladder is None and s.client.models == ["sonnet", "opus"]
    run(s._ladder_before_yield(user_item()))              # and it stays there, no repeated switch
    assert s.client.models == ["sonnet", "opus"]


def test_message_during_a_judged_turn_joins_it_and_keeps_held_replies(monkeypatch):
    s = Session()
    verdicts(monkeypatch, ("done", ""))

    async def go():
        await s._ladder_before_yield(user_item("first"))
        s._ladder_hold(text_wire("held draft"))
        await s._ladder_before_yield(user_item("second"))     # arrives before the result
        assert len(s._ladder.held) == 1 and "second" in s._ladder.user_text
        await s._ladder_on_result(result_msg("held draft"))

    run(go())
    assert len(s.sent) == 1


def test_verifier_prompt_lets_a_permitted_question_through_for_a_claude_attempt():
    tracker = sme._TurnTracker()
    claude = sme._build_verification_prompt(tracker, "Send it? Here is the text.", True, ["- Bash({}) -> ok"], claude_attempt=True)
    assert "NOT unfinished work" in claude and "Never OK a reply that asks the user something" not in claude
    cascade = sme._build_verification_prompt(tracker, "Send it?", True, ["- x -> ok"])
    assert "Never OK a reply that asks the user something" in cascade and "NOT unfinished work" not in cascade


# --- a hot cache is not given up for a short turn ------------------------------

def internal_item(text="check"):
    item = user_item(text)
    item["memory_advice_for"] = None
    return item


def test_may_descend_rules():
    assert cl.may_descend(True, False, 0)                    # cold cache: the rewrite is due anyway
    assert not cl.may_descend(False, False, 99)              # internal notes keep the model they find
    assert not cl.may_descend(False, True, cl.DESCEND_MIN_CALLS - 1)
    assert cl.may_descend(False, True, cl.DESCEND_MIN_CALLS)


def test_turn_counts_calls():
    turn = cl.LadderTurn(user_text="x")
    turn.observe(tool_wire("a"))
    turn.observe(text_wire("b"))
    assert turn.calls == 2


def test_internal_note_on_hot_cache_keeps_raised_model():
    import time

    s = Session()
    s._ladder_model, s._ladder_last_result_at = "sonnet", time.monotonic()
    run(s._ladder_before_yield(internal_item()))
    assert s.client.models == [] and s._ladder.model == "sonnet"


def test_internal_note_keeps_the_model_even_on_a_cold_cache():
    # 2026-12-31, the owner: the ladder never goes down by itself; an internal note has no advice, so it keeps the model.
    s = Session()
    s._ladder_model, s._ladder_last_result_at = "opus", None
    run(s._ladder_before_yield(internal_item()))
    assert s.client.models == [] and s._ladder.model == "opus"


def test_a_real_message_keeps_the_model_unless_the_advice_says_clearly_simple():
    s = Session()
    s._ladder_model, s._ladder_last_result_at = "opus", None
    run(s._ladder_before_yield(user_item()))                         # no advice
    assert s.client.models == [] and s._ladder.model == "opus"
    s._ladder = None
    run(s._ladder_before_yield(advised_item(rung=0, simple=False)))  # advice lower, but not clearly simple
    assert s.client.models == [] and s._ladder.model == "opus"
    s._ladder = None
    run(s._ladder_before_yield(advised_item(rung=1, simple=False)))  # never mind which rung it names
    assert s.client.models == []
    s._ladder = None
    run(s._ladder_before_yield(simple_item()))                       # clearly simple: down
    assert s.client.models == ["haiku"]


def test_the_advice_may_raise_the_model_without_clearly_simple():
    s = Session()
    s._ladder_model, s._ladder_last_result_at = "haiku", None
    run(s._ladder_before_yield(advised_item(rung=1)))
    assert s.client.models == ["sonnet"]


def test_a_clearly_simple_message_descends_on_a_hot_cache_only_after_raised_work(monkeypatch):
    import time

    s = Session()
    s._ladder_model, s._ladder_last_result_at, s._ladder_raised_calls = "sonnet", time.monotonic(), 2
    run(s._ladder_before_yield(simple_item()))
    assert s.client.models == []
    s._ladder = None
    s._ladder_raised_calls = 8
    run(s._ladder_before_yield(simple_item()))
    assert s.client.models == ["haiku"] and s._ladder_raised_calls == 0


def test_start_rung_rule():
    assert cl.start_rung(None, False, None, 0, 3) == 1          # a new session: the main rung
    assert cl.start_rung(None, False, 2, 0, 3) == 2             # no advice: kept
    assert cl.start_rung(0, False, 2, 0, 3) == 2                # lower advice without clearly simple: kept
    assert cl.start_rung(0, True, 2, 0, 3) == 0                 # clearly simple: down
    assert cl.start_rung(0, True, 2, 2, 3) == 2                 # never below the floor
    assert cl.start_rung(2, False, 0, 0, 3) == 2                # up: allowed
    assert cl.start_rung(None, False, None, 0, 1) == 0


# --- the stall guard: a turn going round in circles is raised to the top rung in the middle of it ------------------

def result_wire(call_id, content, is_error=False):
    block = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    if is_error:
        block["is_error"] = True
    return {"type": "user", "message": {"content": [block]}}


def call(turn, n, name="viewer_restart", content='{"ok":true,"level":"main","errors":[]}', args=None):
    turn.observe({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"c{n}", "name": name,
                                                                 "input": {"n": n} if args is None else args}]}})
    turn.observe(result_wire(f"c{n}", content))


def test_result_failed_reads_the_flag_and_the_words():
    assert cl.result_failed({"is_error": True, "content": "x"})
    assert cl.result_failed({"content": 'unknown command "edit.entity.set"'})
    assert cl.result_failed({"content": "the game is not running in the viewer: viewer_restart first"})
    assert cl.result_failed({"content": '{"ok":false}'})
    assert not cl.result_failed({"content": '{"ok":true,"level":"main","errors":[]}'})
    assert not cl.result_failed({"content": "built drag-race-0.2.0.fex: 12.6 KB"})


def test_stall_by_failures():
    turn = cl.LadderTurn(user_text="x")
    for n in range(3):
        call(turn, n, name=f"t{n}", content="HTTP 404")
    assert turn.stall_reason() == ""
    call(turn, 3, name="t3", content="HTTP 404")
    assert "4 tool calls failed" in turn.stall_reason()


def test_stall_by_the_same_tool_over_time():
    turn = cl.LadderTurn(user_text="x")
    for n in range(8):
        call(turn, n, args={})                          # eight restarts that all went well
    assert turn.stall_reason(now=turn.began_at + 100) == ""          # quick: a loop, but not for long
    assert "viewer_restart called 8 times" in turn.stall_reason(now=turn.began_at + 300)


def test_the_same_tool_on_different_things_is_not_a_loop():
    # 2026-12-18: eleven mailboxes listed one by one were taken for a loop and the turn went to a dearer model.
    turn = cl.LadderTurn(user_text="x")
    for n in range(11):
        call(turn, n, name="email_list_messages", args={"address": f"box{n}@x.org", "folder": "INBOX"})
    assert turn.stall_reason(now=turn.began_at + 600) == ""


def test_stall_by_a_long_turn_needs_failures_or_a_loop():
    turn = cl.LadderTurn(user_text="x")
    for n in range(30):
        turn.observe(tool_wire(f"w{n}"))                # 30 calls (all "Bash")
        turn.observe(result_wire(f"w{n}", "fine"))
    turn.tool_counts = {f"t{i}": 1 for i in range(30)}  # thirty different tools: no loop, no failure
    assert turn.stall_reason(now=turn.began_at + 3000) == ""
    turn.failures = 1
    assert "calls in" in turn.stall_reason(now=turn.began_at + 3000)
    assert turn.stall_reason(now=turn.began_at + 100) == ""


def test_stall_not_on_the_top_rung_or_twice():
    turn = cl.LadderTurn(user_text="x", rung=2)
    turn.failures = 10
    assert turn.stall_reason() == ""
    turn = cl.LadderTurn(user_text="x")
    turn.failures = 10
    turn.raise_to_top("why")
    assert turn.is_top and turn.stalled and turn.escalations[-1].startswith("haiku: stalled")


def test_stall_check_raises_the_session_one_rung():
    session = Session()
    run(session._ladder_before_yield(simple_item()))
    turn = session._ladder
    assert turn is not None and turn.model == "haiku"
    turn.failures = 5
    run(session._ladder_stall_check())
    assert turn.model == "sonnet" and session._ladder_model == "sonnet" and session.client.models[-1] == "sonnet"
    run(session._ladder_stall_check())                   # the new rung starts with a clean count
    assert session.client.models.count("sonnet") == 1 and "opus" not in session.client.models
    turn.failures = 5                                    # stuck there too: one more rung
    run(session._ladder_stall_check())
    assert turn.is_top and session.client.models[-1] == "opus"
    assert not session._ladder_hold(text_wire("on the top rung nothing is held"))


def test_stall_check_leaves_the_turn_if_the_switch_fails():
    session = Session(FakeClient())
    run(session._ladder_before_yield(simple_item()))
    session.client.fail = True
    session._ladder.failures = 5
    run(session._ladder_stall_check())
    assert session._ladder.model == "haiku"


def test_a_turn_raised_in_its_middle_sends_what_the_lower_rung_said_before_the_answer(monkeypatch):
    # 2026-12-02, the 14:00 mail report: the lower rung's opening line was held, the turn was raised to the top model,
    # whose report went out at once; the held line went out only at the end, after it, and a background turn relayed
    # that line as its result -- the report was lost.
    verdicts(monkeypatch)
    session = Session()
    run(session._ladder_before_yield(simple_item()))
    assert session._ladder_hold(text_wire("I will check the mail now."))
    session._ladder.failures = 5
    run(session._ladder_stall_check())
    assert [cl.visible_text(e["message"]) for e in session.sent] == ["I will check the mail now."]
    assert session._ladder_hold(text_wire("The report."))       # the middle rung is judged too
    run(session._ladder_on_result(result_msg("The report.")))
    assert [cl.visible_text(e["message"]) for e in session.sent] == ["I will check the mail now.", "The report."]


def _call(tool, **args):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool, "name": tool, "input": args}]}}


def test_a_report_that_only_looked_its_tool_up_is_not_done():
    turn = cl.LadderTurn(user_text="report on the mail")
    turn.observe(_call("mcp__caroline-tools__describe_tool", name="email_list_messages"))
    assert "email_list_messages" in turn.unused_lookup()
    turn.observe(_call("mcp__caroline-tools__call_tool", name="email_list_messages", args={}))
    assert turn.unused_lookup() == ""


def test_a_direct_call_counts_and_the_owners_own_turn_is_left_to_the_checker():
    turn = cl.LadderTurn(user_text="report")
    turn.observe(_call("mcp__caroline-tools__describe_tool", name="email_list_messages"))
    turn.observe(_call("mcp__caroline-email__email_list_messages"))
    assert turn.unused_lookup() == ""
    asked = cl.LadderTurn(user_text="what does the tool take?", real_user=True)
    asked.observe(_call("mcp__caroline-tools__describe_tool", name="email_list_messages"))
    assert asked.unused_lookup() == ""


def test_the_result_of_a_stopped_turn_shows_nothing_and_climbs_nowhere(monkeypatch):
    """Stop is final: the engine can still deliver the stopped turn's result before the kill reaches it (2026-12-18)."""
    s = Session()
    calls = verdicts(monkeypatch, ("up", "not finished"))

    async def go():
        await s._ladder_before_yield(user_item())
        s._ladder_observe(text_wire("draft"))
        assert s._ladder_hold(text_wire("draft"))
        s.user_stop_requested = True
        return await s._ladder_on_result(result_msg("draft"))

    assert run(go()) is True
    assert s.sent == [] and s.queue == [] and calls == []          # nothing shown, nothing queued, nobody asked
    assert not s._ladder.active


def test_stall_step_climbs_one_rung_at_a_time():
    # SW on Codex (2026-12-18): a stuck cheap model goes to the next rung, not straight to the most expensive one.
    turn = cl.LadderTurn(user_text="t", rungs=("a", "b", "c", "d"), stall_step=True)
    turn.raise_after_stall("looping")
    assert turn.model == "b" and not turn.stalled and turn.tool_counts == {} and turn.failures == 0
    turn.raise_after_stall("looping again")
    turn.raise_after_stall("and again")
    assert turn.model == "d" and turn.stalled and turn.stall_reason() == ""


def test_without_stall_step_the_guard_goes_to_the_top():
    turn = cl.LadderTurn(user_text="t", rungs=("a", "b", "c", "d"))
    turn.raise_after_stall("looping")
    assert turn.model == "d" and turn.stalled


def test_sw_rungs_each_have_their_role():
    from app import sw_codex
    assert len(sw_codex.GOOD_FOR) == len(sw_codex.RUNGS) and "z-ai/glm-5.3" not in sw_codex.RUNGS


def test_sw_codex_replaces_the_coding_agent_instructions(tmp_path):
    from app import sw_codex
    overrides = sw_codex.instructions_overrides(str(tmp_path))
    assert any(o.startswith("model_instructions_file=") for o in overrides)
    assert (tmp_path / "caroline-sw-instructions.md").read_text(encoding="utf-8") == sw_codex.BASE_INSTRUCTIONS
    assert "include_permissions_instructions=false" in overrides
    assert len(sw_codex.BASE_INSTRUCTIONS) < 600       # was 21 thousand characters of a coding agent's manual


def test_a_sw_thread_is_kept_apart_from_the_codex_thread(tmp_path):
    # 2026-12-19: SW on Codex resumed the person's ChatGPT thread and Codex refused the DeepSeek model it was asked for.
    from app import durability as d
    ws = str(tmp_path)
    d.save_tab_session_id(ws, "1", "chatgpt-thread", "openai")
    assert d.load_tab_session_id(ws, "1", "sw") is None
    d.save_tab_session_id(ws, "1", "sw-thread", "sw")
    assert d.load_tab_session_id(ws, "1", "openai") == "chatgpt-thread" and d.load_tab_session_id(ws, "1", "sw") == "sw-thread"
    d.clear_tab_session_id(ws, "1", "sw")
    assert d.load_tab_session_id(ws, "1", "sw") is None and d.load_tab_session_id(ws, "1", "openai") == "chatgpt-thread"


def test_the_verifier_may_ask_the_same_rung_to_finish_once():
    from app import small_model_engine as sme
    assert sme.read_claude_attempt_verdict(f"{sme.RETRY_SENTINEL} two boxes left", True, True) == ("retry", "two boxes left")
    assert sme.read_claude_attempt_verdict(f"{sme.RETRY_SENTINEL} two boxes left", True, False)[0] == "done"
    turn = cl.LadderTurn(user_text="t", rungs=("a", "b", "c"))
    turn.retry_rung("two left")
    assert turn.model == "a" and turn.retried
    turn.next_rung("still not")
    assert turn.model == "b" and not turn.retried


# --- the top rung going round in circles is stopped (2026-12-19) ------------------------------------------------------

def test_stuck_only_on_the_top_rung_and_only_for_repeated_failed_calls():
    top = cl.LadderTurn(user_text="x", rung=2)
    for n in range(cl.STUCK_REPEATS + 4):
        call(top, n, name="read_file", content="failed: 'path'")             # each with other arguments: not a repeat
    assert top.stuck_reason() == ""
    for n in range(cl.STUCK_REPEATS):
        call(top, 100 + n, name="read_file", content="failed: 'path'", args={})
    assert top.stuck_reason() == ""                                          # the first of them was new
    call(top, 200, name="read_file", content="failed: 'path'", args={})
    assert "already failed" in top.stuck_reason()
    call(top, 201, name="read_file", content="the text")                     # something worked: from the start again
    assert top.stuck_reason() == ""
    low = cl.LadderTurn(user_text="x")
    for n in range(30):
        call(low, n, name="read_file", content="failed: 'path'", args={})
    assert low.stuck_reason() == "" and low.stall_reason()                   # below the top the guard climbs instead
    low.raise_to_top("why")
    assert low.stuck_reason() == ""                                          # the top rung starts with a clean count


@pytest.mark.parametrize("engine", ["claude", "openai"])
def test_the_stuck_top_rung_is_stopped_once_with_a_report_of_why(engine, monkeypatch):
    """2026-12-23, owner: a task goes on openly with the narrator, or stops with a report of why it did not work."""
    session = Session()
    session.engine_kind = engine
    stops, cancelled = [], []

    async def interrupt():
        stops.append(1)

    session.client.interrupt = interrupt
    monkeypatch.setattr("app.chat_session_mixins.ladder.REGISTRY.cancel_for_tab", lambda tab: cancelled.append(tab) or 2)
    session._ladder = turn = cl.LadderTurn(user_text="x", rung=2, real_user=True)
    for n in range(cl.STUCK_REPEATS + 1):
        call(turn, n, name="mcp__caroline__call_tool", content="Error: 502 Bad Gateway\nmore", args={"name": "notes_search"})
    run(session._ladder_stall_check())
    run(session._ladder_stall_check())
    assert stops == [1] and turn.gave_up
    assert run(session._ladder_on_result(object())) is False                 # the turn ends as usual ...
    [report] = [e["message"]["message"]["content"][0]["text"] for e in session.sent]
    assert "- notes_search: Error: 502 Bad Gateway\n" in report              # ... with the tool that failed and its answer,
    assert session.must_show                                                 # which no reply check may withhold,
    assert cancelled == ["t"]                                                # its operations do not take it up again,
    assert not session.queue and not turn.active and session._post_turn_checks_halted   # and nothing starts it again


def test_the_stop_report_names_each_failing_tool_once_by_its_own_name():
    turn = cl.LadderTurn(user_text="x", rung=2)
    call(turn, 1, name="mcp__caroline__run_command", content="failed: missing 'command'", args={})
    call(turn, 2, name="mcp__caroline__run_command", content="failed: missing 'command' again", args={})
    call(turn, 3, name="mcp__caroline__call_tool", content="Error: 502 Bad Gateway", args={"name": "notes_search"})
    report = cl.gave_up_text(turn)
    assert report.count("run_command") == 1 and "missing 'command' again" in report and "- notes_search: Error: 502" in report
    call(turn, 4, name="read_file", content="the text")                     # something worked: the failures before it are gone
    assert "What failed" not in cl.gave_up_text(turn)


# --- lines between tool calls go out at once ----------------------------------------------------------------------------

async def _step(s, wire):
    """One message through the engine loop's ladder steps (engine_lifecycle.py): observe, release, hold or send."""
    s._ladder_observe(wire)
    await s._ladder_release_lines_between_calls(wire)
    if not s._ladder_hold(wire):
        s.sent.append({"type": "sdk_message", "message": wire})


def _said(s):
    return [t for t in (cl.visible_text(e["message"]) for e in s.sent) if t]


def test_a_line_before_a_tool_call_goes_out_at_once_and_only_the_last_text_waits_for_the_verdict(monkeypatch):
    # 2026-12-05, a novice session in the Ferret constructor: every line of the lower rung waited for the end of its
    # attempt, and the person heard nothing for 40-272 s at the start of every step.
    verdicts(monkeypatch, ("done", ""))
    s = Session()

    async def go():
        await s._ladder_before_yield(user_item())
        await _step(s, text_wire("I am putting the asteroids in."))
        assert _said(s) == []
        await _step(s, tool_wire("t1"))
        assert _said(s) == ["I am putting the asteroids in."]
        await _step(s, text_wire("Done: they spin and fly at you."))
        assert _said(s) == ["I am putting the asteroids in."]          # the answer waits for the verdict
        return await s._ladder_on_result(result_msg("Done: they spin and fly at you."))

    assert run(go()) is False
    assert _said(s) == ["I am putting the asteroids in.", "Done: they spin and fly at you."]


def test_a_line_said_with_a_tool_call_is_not_held_and_a_subagents_call_releases_nothing():
    turn = cl.LadderTurn(user_text="x")
    both = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Looking at the scene."},
                                                         {"type": "tool_use", "id": "t2", "name": "Bash", "input": {}}]}}
    assert cl.calls_a_tool(both) and not turn.should_hold(both)
    assert turn.should_hold(text_wire("the answer"))
    assert not cl.calls_a_tool({**tool_wire(), "parent_tool_use_id": "p1"}) and not cl.calls_a_tool(None)
    assert not cl.calls_a_tool({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]}})


def test_a_rejected_attempt_keeps_its_lines_between_calls_shown_once_and_drops_its_answer(monkeypatch):
    verdicts(monkeypatch, ("up", "the asteroids do not move"), ("done", ""))
    s = Session()

    async def go():
        await s._ladder_before_yield(user_item())
        await _step(s, text_wire("Starting with the asteroids."))
        await _step(s, tool_wire("t1"))
        await _step(s, text_wire("haiku draft"))
        assert await s._ladder_on_result(result_msg("haiku draft")) is True
        assert _said(s) == ["Starting with the asteroids."]
        await _step(s, text_wire("sonnet answer"))
        return await s._ladder_on_result(result_msg("sonnet answer"))

    assert run(go()) is False
    assert _said(s) == ["Starting with the asteroids.", "sonnet answer"]
