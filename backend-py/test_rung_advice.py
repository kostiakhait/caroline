"""The start rung decided by a model (app/rung_advice.py, app/microagents/turn_rung_advice.py) and its wiring
into the Claude ladder, the Codex ladder and the sw cascade. Run: python -m pytest test_rung_advice.py -q"""

import asyncio

import pytest

from app import codex_rungs
from app import rung_advice as ra
from app import small_model_engine as sme
from app.engines.codex_engine import CodexEngine, CodexOptions
from app.engines.codex_rpc import CodexRpcError
from app.microagents import turn_rung_advice as tra
from test_claude_ladder import Session, result_msg, run, text_wire, user_item, verdicts


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, provider: None)
    monkeypatch.delenv("CAROLINE_NO_LADDER", raising=False)
    monkeypatch.setattr("app.task_model.enabled", lambda tab_id: False)      # a held model: test_task_model.py
    ra._memory.clear()
    return tmp_path


def advice(monkeypatch, *answers):
    """advise() replaced: returns the given answers in turn; the calls are recorded."""
    calls, queue = [], list(answers)

    async def fake(engine, ladder, request, dialogue, ws, tab, reaction=None):
        calls.append({"engine": engine, "ladder": [m for m, _ in ladder], "request": request, "reaction": reaction})
        answer = queue.pop(0) if queue else (None, "")
        ra.note_clearly_simple(tab, answer[2] if len(answer) > 2 else (False if answer[0] is not None else None))
        return answer[:2]

    monkeypatch.setattr(ra, "advise", fake)
    return calls


async def begin_and_yield(s, item):
    s._rung_advice_begin(item)
    await s._ladder_before_yield(item)


# --- the microagent --------------------------------------------------------------

def test_verify():
    ladder = [{"model": "haiku"}, {"model": "sonnet"}, {"model": "opus"}]
    ok = {"start_rung": 2, "why": "a court matter", "may_act_for_user": False, "clearly_simple": False}
    assert tra.verify_rung_advice({"ladder": ladder}, ok) is None
    assert tra.verify_rung_advice({"ladder": ladder}, {"start_rung": 2, "why": "a court matter"})   # may_act_for_user missing
    assert tra.verify_rung_advice({"ladder": ladder}, {**ok, "clearly_simple": None})           # clearly_simple missing
    assert tra.verify_rung_advice({"ladder": ladder}, {"start_rung": 3, "why": "x"})
    assert tra.verify_rung_advice({"ladder": ladder}, {"start_rung": True, "why": "x"})
    assert tra.verify_rung_advice({"ladder": ladder}, {"start_rung": "1", "why": "x"})
    assert tra.verify_rung_advice({"ladder": ladder}, {"start_rung": 0, "why": " "})


def test_prompt_shows_ladder_history_and_reaction():
    text = tra.prompt_rung_advice({
        "request": "read the court documents", "dialogue": "User: hi", "reaction": -0.7,
        "ladder": [{"model": "haiku", "good_for": "small"}, {"model": "opus", "good_for": "big"}],
        "history": [{"ago": "3 min", "engine": "claude", "request": "the order", "started": "haiku", "ended": "sonnet",
                     "escalation_notes": ["haiku: facts not in the tool output"]}],
    }, None)
    assert "0: haiku -- small" in text and "1: opus -- big" in text
    assert "started on haiku, ended on sonnet" in text and "facts not in the tool output" in text
    assert "-0.70" in text and "read the court documents" in text
    assert "unknown" in tra.prompt_rung_advice({"request": "x", "ladder": []}, None)


# --- the history -----------------------------------------------------------------

def test_history_is_a_ring_mirrored_to_disk(isolated):
    ws = str(isolated)
    for i in range(ra.HISTORY_KEPT + 3):
        ra.record(ws, "t1", "claude", f"request {i}", ra.CLAUDE_LADDER, 0, 1, ["haiku: missing"])
    history = ra.recent(ws, "t1")
    assert len(history) == ra.HISTORY_KEPT and history[-1]["request"] == f"request {ra.HISTORY_KEPT + 2}"
    assert history[-1]["started"] == "haiku" and history[-1]["ended"] == "sonnet"
    ra._memory.clear()                                        # a restart
    assert ra.recent(ws, "t1") == history
    assert ra.recent(ws, "other") == []


def test_history_failure_never_raises():
    ra.record("Z:/does/not/exist", "t", "sw", "x", ra.CLAUDE_LADDER, 0, 0)


# --- advise() --------------------------------------------------------------------

def local_agent(monkeypatch, output=None, error=None, delay=0.0):
    seen = []

    async def fake(agent, module, agent_input):
        seen.append(agent_input)
        await asyncio.sleep(delay)
        if error:
            raise error
        return {"status": "ok", "output": output}

    monkeypatch.setattr("app.plugins.voice_api._run_local_microagent", fake)
    return seen


def test_advise_returns_the_step_and_passes_history_and_reaction(monkeypatch, isolated):
    ws = str(isolated)
    ra.record(ws, "t", "claude", "the court order", ra.CLAUDE_LADDER, 0, 1, ["haiku: invented facts"])
    seen = local_agent(monkeypatch, {"start_rung": 2, "why": "legal matter, previous answer was corrected"})

    async def go():
        reaction = asyncio.get_running_loop().create_future()
        reaction.set_result(-0.8)
        return await ra.advise("claude", ra.CLAUDE_LADDER, "you got it wrong", "User: ...", ws, "t", reaction)

    # Opus is never a start step: asked for anyway, the turn starts on Sonnet; Opus only by escalation.
    assert run(go()) == (1, "legal matter, previous answer was corrected")
    assert seen[0]["reaction"] == -0.8 and seen[0]["history"][0]["ended"] == "sonnet"
    assert [s["model"] for s in seen[0]["ladder"]] == ["haiku", "sonnet"]


def test_advise_failure_out_of_range_and_timeout_mean_no_advice(monkeypatch, isolated):
    ws = str(isolated)
    local_agent(monkeypatch, error=RuntimeError("down"))
    assert run(ra.advise("sw", ra.CLAUDE_LADDER, "x", "", ws, "t")) == (None, "")
    local_agent(monkeypatch, {"start_rung": 7, "why": "x"})
    assert run(ra.advise("sw", ra.CLAUDE_LADDER, "x", "", ws, "t"))[0] is None
    monkeypatch.setattr(ra, "ADVICE_TIMEOUT_S", 0.05)
    local_agent(monkeypatch, {"start_rung": 1, "why": "x"}, delay=1.0)
    assert run(ra.advise("sw", ra.CLAUDE_LADDER, "x", "", ws, "t")) == (None, "")


def test_reaction_not_ready_in_time_is_unknown(monkeypatch, isolated):
    monkeypatch.setattr(ra, "REACTION_WAIT_S", 0.05)
    seen = local_agent(monkeypatch, {"start_rung": 0, "why": "small talk"})

    async def go():
        never = asyncio.get_running_loop().create_future()
        return await ra.advise("claude", ra.CLAUDE_LADDER, "hi", "", str(isolated), "t", never)

    assert run(go())[0] == 0 and seen[0]["reaction"] is None


# --- Claude --------------------------------------------------------------------

def test_claude_turn_starts_on_the_advised_rung(monkeypatch):
    s = Session()
    calls = advice(monkeypatch, (1, "documents of a court case"))
    run(begin_and_yield(s, user_item("read the documents and tell me my prospects")))
    assert s.client.models == ["sonnet"] and s._ladder.rung == 1 and s._ladder.start_rung == 1
    assert calls[0]["engine"] == "claude" and calls[0]["ladder"] == ["haiku", "sonnet", "opus"]


def test_claude_no_advice_starts_a_new_session_on_the_main_rung(monkeypatch):
    s = Session()
    advice(monkeypatch, (None, ""))
    run(begin_and_yield(s, user_item("what's the weather")))
    assert s.client.models == ["sonnet"]


def test_claude_goes_down_only_on_a_clearly_simple_advice(monkeypatch):
    s = Session()
    s._ladder_model = "opus"
    advice(monkeypatch, (0, "a lookup", False), (0, "hello", True))
    run(begin_and_yield(s, user_item("what is in the folder")))
    assert s.client.models == [] and s._ladder.model == "opus"
    s._ladder = None
    run(begin_and_yield(s, user_item("thanks")))
    assert s.client.models == ["haiku"]


def test_claude_advised_top_rung_is_not_judged(monkeypatch):
    s = Session()
    advice(monkeypatch, (2, "legal"))
    judged = verdicts(monkeypatch)

    async def go():
        await begin_and_yield(s, user_item())
        assert s._ladder_hold(text_wire("opus answer")) is False
        return await s._ladder_on_result(result_msg("opus answer"))

    assert run(go()) is False and judged == [] and s.client.models == ["opus"]


def test_pinned_model_internal_notes_and_continuations_are_not_advised(monkeypatch):
    s = Session()
    calls = advice(monkeypatch)
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, p: "opus")
    run(begin_and_yield(s, user_item()))
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, p: None)
    internal = user_item("[Internal: a reminder]")
    internal["memory_advice_for"] = None
    run(begin_and_yield(s, internal))
    cont = user_item("go on")
    cont["ladder_continuation"] = True
    run(begin_and_yield(s, cont))
    assert calls == []


def test_settled_claude_turn_goes_to_the_history(monkeypatch, isolated):
    s = Session()
    s.workspace_dir = str(isolated)
    advice(monkeypatch, (0, "a lookup", True))
    verdicts(monkeypatch, ("up", "facts not in the tool output"), ("done", ""))

    async def go():
        await begin_and_yield(s, user_item("what did the order decide"))
        s._ladder_hold(text_wire("haiku draft"))
        assert await s._ladder_on_result(result_msg("haiku draft")) is True
        await s._ladder_before_yield(s.queue.pop(0))
        s._ladder_hold(text_wire("sonnet answer"))
        assert await s._ladder_on_result(result_msg("sonnet answer")) is False

    run(go())
    [entry] = ra.recent(str(isolated), "t")
    assert entry["engine"] == "claude" and entry["started"] == "haiku" and entry["ended"] == "sonnet"
    assert "facts not in the tool output" in entry["escalation_notes"][0]


def test_message_joining_a_judged_turn_drops_its_advice(monkeypatch):
    s = Session()
    advice(monkeypatch, (0, "x", True), (2, "y"))

    async def go():
        await begin_and_yield(s, user_item("first"))
        s._ladder_hold(text_wire("held"))
        second = user_item("second")
        s._rung_advice_begin(second)
        task = second["rung_advice_task"]
        await s._ladder_before_yield(second)
        await asyncio.sleep(0)
        return task

    task = run(go())
    assert task.cancelled() and s.client.models == ["haiku"]


# --- Codex -----------------------------------------------------------------------

CODEX_RUNGS = ("cheap-m", "main-m", "strong-m")


def codex_session(monkeypatch, isolated, rungs=CODEX_RUNGS):
    s = Session()
    s.engine_kind, s.workspace_dir = "openai", str(isolated)

    async def fake_resolve(ws, models, assign=None):
        return codex_rungs.Resolution(rungs)

    monkeypatch.setattr(codex_rungs, "resolve", fake_resolve)
    return s


def test_codex_climbs_its_models_by_the_advice(monkeypatch, isolated):
    s = codex_session(monkeypatch, isolated)
    calls = advice(monkeypatch, (1, "a document"))
    verdicts(monkeypatch, ("done", ""))
    first = user_item("read the contract")
    run(begin_and_yield(s, first))
    assert calls[0]["engine"] == "codex" and calls[0]["ladder"] == list(CODEX_RUNGS)
    assert s.client.models == ["main-m"] and s._ladder.rungs == CODEX_RUNGS
    run(s._ladder_on_result(result_msg()))
    [entry] = ra.recent(str(isolated), "t")
    assert entry["engine"] == "codex" and entry["started"] == "main-m" and entry["ended"] == "main-m"


def test_codex_without_rungs_has_no_ladder(monkeypatch, isolated):
    s = codex_session(monkeypatch, isolated, rungs=None)
    advice(monkeypatch, (2, "x"))
    run(begin_and_yield(s, user_item("hi")))
    assert s._ladder is None and s.client.models == []


class FakeRpc:
    def __init__(self, reject=()):
        self.calls, self.reject = [], set(reject)

    async def request(self, method, params, timeout=None):
        self.calls.append((method, params))
        if any(key in params for key in self.reject):
            raise CodexRpcError(-32602, "unsupported")
        return {}


def test_codex_turn_start_carries_model_and_effort_and_survives_rejections():
    hi = [{"type": "text", "text": "hi"}]
    engine = CodexEngine(CodexOptions(codex_exe="x", codex_home="h", cwd=".", effort="medium"))
    engine._thread_id = "th"
    engine._rpc = FakeRpc()
    run(engine._start_turn(hi))
    assert engine._rpc.calls == [("turn/start", {"threadId": "th", "input": hi, "effort": "medium"})]   # never Codex's default
    run(engine.set_model("main-m"))
    engine._rpc = FakeRpc()
    run(engine._start_turn(hi))
    assert engine._rpc.calls == [("turn/start", {"threadId": "th", "input": hi, "model": "main-m", "effort": "medium"})]
    assert engine._model == "main-m"
    engine._rpc = FakeRpc(reject={"effort"})
    run(engine._start_turn(hi))
    assert [sorted(k for k in p if k in ("model", "effort")) for _, p in engine._rpc.calls] == [["effort", "model"], ["model"]]
    engine._rpc = FakeRpc(reject={"model"})
    run(engine._start_turn(hi))
    assert [sorted(k for k in p if k in ("model", "effort")) for _, p in engine._rpc.calls] == [
        ["effort", "model"], ["model"], ["effort"]]                        # an unknown model: the turn runs on the thread's


def test_codex_model_list_reads_every_page():
    class Pages(FakeRpc):
        async def request(self, method, params, timeout=None):
            self.calls.append((method, params))
            if "cursor" not in params:
                return {"data": [{"model": "a"}], "nextCursor": "c1"}
            return {"data": [{"model": "b"}], "nextCursor": None}

    engine = CodexEngine(CodexOptions(codex_exe="x", codex_home="h", cwd="."))
    engine._rpc = Pages()
    assert [m["model"] for m in run(engine.list_models())] == ["a", "b"]
    assert all(p["includeHidden"] is False for _, p in engine._rpc.calls)


# --- sw --------------------------------------------------------------------------

def test_sw_start_is_the_highest_of_the_three():
    assert sme._raised_by_rung_advice(1, None, "t") == 1
    assert sme._raised_by_rung_advice(2, 1, "t") == 2          # only ever raises
    assert sme._raised_by_rung_advice(0, 3, "t") == 3


# --- the SW cascade keeps the tier it is on (2026-12-31) ------------------------------------------------------------

def test_sw_cascade_keeps_the_last_tier_unless_the_advice_says_clearly_simple(isolated):
    ws = str(isolated)
    assert sme._kept_tier(0, None, ws, "t", 4) == 0                    # no history: the start it had
    ra.record(ws, "t", "sw", "model the plane", ra.CLAUDE_LADDER, 1, 2, [])
    assert sme._kept_tier(0, None, ws, "t", 4) == 2                    # no advice: kept
    ra.note_clearly_simple("t", False)
    assert sme._kept_tier(0, 0, ws, "t", 4) == 2                       # lower advice, not clearly simple: kept
    ra.note_clearly_simple("t", True)
    assert sme._kept_tier(0, 0, ws, "t", 4) == 0                       # clearly simple: down
    assert sme._kept_tier(3, None, ws, "t", 4) == 3                    # up is never held back


def test_sw_fast_lane_answers_only_on_the_bottom_tier(isolated):
    ws = str(isolated)
    assert sme._on_bottom_tier(ws, "t")
    ra.record(ws, "t", "sw", "model the plane", ra.CLAUDE_LADDER, 1, 2, [])
    assert not sme._on_bottom_tier(ws, "t")
    ra.record(ws, "t", "sw", "thanks", ra.CLAUDE_LADDER, 0, 0, [])
    assert sme._on_bottom_tier(ws, "t")


def test_sw_checker_never_takes_a_turn_down():
    assert sme.DEESCALATION_ALLOWED is False
