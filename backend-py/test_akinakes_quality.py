"""Plan 1e (PLAN-AKINAKES-AGENTS, the Harrier case 2026-12-29): an agent's lowest model, Caroline's acceptance on Opus, the
ladder's checker reading the task and its acceptance criteria, bus messages in a running round, a cancel that cuts the
round off, and an agent writing to its own Caroline tab only.
Run: python -m pytest test_akinakes_quality.py -q"""

from __future__ import annotations

import asyncio

import pytest

from app import agent_bus, akinakes_agents as aa, claude_ladder as cl, pseudo_tab, send_identity
from app import small_model_engine as sme
from app import workspace_dir as ws
from app.history import SYNTHETIC_TURN_MARKER
from test_claude_ladder import Session, user_item


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    agent_bus._conn = None
    monkeypatch.setattr(pseudo_tab, "_activity_blocked", None)
    monkeypatch.setattr(pseudo_tab, "_activity_engine", None)
    monkeypatch.setattr(pseudo_tab, "_activity_observer", None)
    monkeypatch.setattr(pseudo_tab, "_activity_silent", None)
    monkeypatch.setattr(pseudo_tab, "_round_result_hook", None)
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws_, provider: None)
    monkeypatch.delenv("CAROLINE_NO_LADDER", raising=False)
    aa._running.clear()
    yield tmp_path
    aa._running.clear()
    if agent_bus._conn is not None:
        agent_bus._conn.close()
        agent_bus._conn = None


def _agent(**kw):
    kw.setdefault("name", "Ferret modeller")
    kw.setdefault("purpose", "Model the Hawker Hurricane Mk I for Ferret")
    return aa.create(kw.pop("name"), kw.pop("purpose"), **kw)


def internal_item(text):
    return {"message": {"type": "user", "message": {"role": "user", "content": [
        {"type": "text", "text": SYNTHETIC_TURN_MARKER + text}]}, "parent_tool_use_id": None},
        "is_voice": False, "memory_advice_for": None}


# --- the lowest model ---------------------------------------------------------

def test_the_lowest_model_is_kept_checked_and_cleared():
    rec = _agent(min_model="Sonnet")
    assert rec["minModel"] == "sonnet"
    aa.update(rec["id"], minModel="opus")
    assert aa.load(rec["id"])["minModel"] == "opus"
    aa.update(rec["id"], minModel="")
    assert aa.load(rec["id"])["minModel"] is None
    with pytest.raises(ValueError):
        aa.update(rec["id"], minModel="gpt9")
    assert _agent(name="Other")["minModel"] is None


def test_an_agents_turn_never_starts_below_its_lowest_model():
    rec = _agent(min_model="sonnet")
    s = Session()
    s.tab_id = pseudo_tab.pseudo_tab_id("4", rec["id"])
    asyncio.run(s._ladder_before_yield(internal_item("Akinakes agent round 3: idle check")))
    assert s.client.models == ["sonnet"] and s._ladder.model == "sonnet"


def test_an_agent_without_a_lowest_model_starts_on_the_main_rung_never_the_bottom():
    # 2026-12-31: a round is a new session with no model of its own and no advice: the main rung, not the cheapest.
    rec = _agent()
    s = Session()
    s.tab_id = pseudo_tab.pseudo_tab_id("4", rec["id"])
    asyncio.run(s._ladder_before_yield(internal_item("Akinakes agent round 3: idle check")))
    assert s.client.models == ["sonnet"]


# --- the highest model (2026-12-30: Caroline sets both by how hard the work is) ---------

def test_the_highest_model_is_kept_checked_and_cleared():
    rec = _agent(min_model="haiku", max_model="Sonnet")
    assert rec["maxModel"] == "sonnet"
    aa.update(rec["id"], maxModel="opus")
    assert aa.load(rec["id"])["maxModel"] == "opus"
    aa.update(rec["id"], maxModel="any")
    assert aa.load(rec["id"])["maxModel"] is None
    with pytest.raises(ValueError):
        aa.update(rec["id"], maxModel="gpt9")


def test_the_lowest_model_may_not_stand_above_the_highest():
    with pytest.raises(ValueError):
        _agent(min_model="opus", max_model="sonnet")
    rec = _agent(name="Other", min_model="sonnet", max_model="sonnet")
    with pytest.raises(ValueError):
        aa.update(rec["id"], minModel="opus")
    with pytest.raises(ValueError):
        aa.update(rec["id"], maxModel="haiku")
    aa.update(rec["id"], minModel="haiku", maxModel="opus")   # both at once: checked together
    assert (aa.load(rec["id"])["minModel"], aa.load(rec["id"])["maxModel"]) == ("haiku", "opus")


def test_an_agents_ladder_ends_at_its_highest_model():
    rec = _agent(max_model="sonnet")
    s = Session()
    s.tab_id = pseudo_tab.pseudo_tab_id("4", rec["id"])
    assert asyncio.run(s._ladder_rungs()) == ("haiku", "sonnet")
    asyncio.run(s._ladder_before_yield(internal_item("Akinakes agent round 3: idle check")))
    turn = s._ladder
    turn.raise_after_stall("stuck")                  # the stall guard climbs, but not past sonnet
    turn.raise_after_stall("stuck again")
    assert turn.model == "sonnet" and turn.is_top


def test_a_safety_filter_does_not_lift_an_agent_past_its_highest_model():
    rec = _agent(max_model="haiku")
    s = Session()
    s.engine_kind = "claude"
    s.tab_id = pseudo_tab.pseudo_tab_id("4", rec["id"])
    s._ladder_model = "haiku"
    assert not s._refusal_can_move_up()
    s.tab_id = "1"                                   # Caroline's own tab: the whole ladder
    assert s._refusal_can_move_up()


def test_caroline_is_told_to_choose_both_models_on_create_and_on_change():
    from app.plugins import akinakes_agents_plugin as plugin
    tools = {t.name: t for t in plugin.PLUGIN.tools}
    assert "max_model" in tools["agent_create"].input_schema and "max_model" in tools["agent_update"].input_schema
    assert "every time you create an agent AND every time you" in plugin._USAGE


def test_caroline_takes_what_agents_sent_her_on_opus():
    s = Session()
    s.tab_id = "4"
    asyncio.run(s._ladder_before_yield(internal_item(aa.BUS_TO_TAB_HEADER + "\n- [message] from agent: Harrier v8 is ready")))
    assert s.client.models == ["opus"] and s._ladder.is_top


def test_the_owners_own_message_is_not_raised():
    s = Session()
    s.tab_id = "4"
    asyncio.run(s._ladder_before_yield(user_item("какая погода")))
    assert s.client.models == ["sonnet"]          # a new session's main rung, not the acceptance's Opus


def test_floor_on_a_shorter_ladder_stops_at_its_top():
    assert cl.floor_rung(["opus"], ("a", "b")) == 1
    assert cl.floor_rung([None, "sonnet"], cl.RUNGS) == 1
    assert cl.floor_rung([None, None], cl.RUNGS) == 0


# --- the checker --------------------------------------------------------------

def test_an_internal_turn_is_judged_against_its_own_text_not_no_text():
    item = internal_item("Akinakes agent \"Ferret modeller\": PURPOSE: model the Hurricane")
    assert cl.user_text_of(item["message"]) == ""
    assert cl.internal_text_of(item["message"]).startswith("Akinakes agent")
    assert SYNTHETIC_TURN_MARKER not in cl.internal_text_of(item["message"])
    s = Session()
    asyncio.run(s._ladder_before_yield(item))
    assert "model the Hurricane" in s._ladder.user_text


def test_the_checker_is_given_the_agents_acceptance_criteria(monkeypatch):
    rec = _agent(conditions="Each view is overlaid on the three-view drawing and the overlay sheet is looked at.")
    aa.correct(rec["id"], "Match the drawing's silhouette, not only the dimensions.")
    seen = {}

    async def fake(user_text, candidate, trace, can_escalate, tab_id, *extra, **kw):
        seen.update(kw)
        return "done", ""

    monkeypatch.setattr(sme, "verify_claude_attempt", fake)
    s = Session()
    s.tab_id = pseudo_tab.pseudo_tab_id("4", rec["id"])

    async def go():
        await s._ladder_before_yield(internal_item("round 4"))
        await s._ladder_on_result(type("R", (), {"result": "v8 built, sha256 listed", "is_error": False, "usage": {}})())

    asyncio.run(go())
    assert "three-view drawing" in seen["criteria"] and "silhouette" in seen["criteria"]
    assert "Hurricane" in seen["criteria"]


def test_criteria_are_empty_for_caroline_tabs():
    assert aa.acceptance_criteria("4") == ""


def test_the_checker_prompt_carries_the_criteria_and_the_cancel_rule():
    prompt = sme._build_verification_prompt(sme._TurnTracker(), "done", True, ["- Bash() -> ALL-DONE"], claude_attempt=True,
                                            criteria="PURPOSE: model the Hurricane")
    assert "ACCEPTANCE CRITERIA" in prompt and "PURPOSE: model the Hurricane" in prompt
    assert "closed pipeline" in prompt
    assert "cancels, stops or replaces the work" in prompt
    plain = sme._build_verification_prompt(sme._TurnTracker(), "done", True, ["- Bash() -> ok"], claude_attempt=True)
    assert "ACCEPTANCE CRITERIA" not in plain


# --- the bus in a running round -----------------------------------------------

class LiveRound:
    ended = False

    def __init__(self):
        self.got = []

    def inject_proactive(self, text, **_kw):
        self.got.append(text)
        return True


def test_a_message_reaches_a_running_round_at_once(monkeypatch):
    rec = _agent()
    live = LiveRound()
    monkeypatch.setattr(pseudo_tab, "activity_session", lambda aid: live if aid == rec["id"] else None)
    aa._running[rec["id"]] = 1.0
    agent_bus.register("tab:4")
    aa.send("tab:4", "Use the 1940 three-view, not the 1942 one", to=rec["id"])
    aa._deliver_to_running_round(aa.load(rec["id"]))
    assert len(live.got) == 1 and "1940 three-view" in live.got[0] and "arrived while you work" in live.got[0]
    assert agent_bus.pending(aa.uid_of(rec["id"])) == 0
    assert rec["id"] in aa._running                       # the round goes on


def test_a_cancel_cuts_the_round_off_and_the_next_round_reads_it(monkeypatch):
    rec = _agent()
    live = LiveRound()
    killed = []
    monkeypatch.setattr(pseudo_tab, "activity_session", lambda aid: live)
    monkeypatch.setattr(pseudo_tab, "kill_activity", lambda aid: killed.append(aid) or 1)
    aa._running[rec["id"]] = 1.0
    with aa._lock:
        r = aa.load(rec["id"])
        r["progress"]["inRound"] = True
        aa.save(r)
    agent_bus.register("tab:4")
    aa.send("tab:4", "Отмена: Харриер не нужен, нужен Харрикейн", to=rec["id"], kind=aa.CANCEL_KIND)
    aa._deliver_to_running_round(aa.load(rec["id"]))
    assert killed == [rec["id"]] and live.got == [] and rec["id"] not in aa._running
    after = aa.load(rec["id"])
    assert after["progress"]["inRound"] is False and after["carried"][0]["kind"] == aa.CANCEL_KIND
    due = aa._due(after, aa._now())
    assert due is not None and due[1] is False and "messages on the bus" in due[0]   # a new round, not a resume

    rounds = []

    class Fresh:
        tab_id = pseudo_tab.pseudo_tab_id("4", rec["id"])

        def inject_proactive(self, text, *_a, **_kw):
            rounds.append(text)
            return True

    async def fresh(*_a, **_k):
        return Fresh()

    monkeypatch.setattr(pseudo_tab, "get_or_create_pseudo_session", fresh)
    monkeypatch.setattr(pseudo_tab, "set_pseudo_turn_task", lambda *a, **k: None)
    monkeypatch.setattr("app.memory_turns.start_service_turn", lambda *a, **k: None)
    aa._get_target = lambda tab: None
    try:
        assert asyncio.run(aa._start_round(aa.load(rec["id"]), *due))
    finally:
        aa._get_target = None
    assert "Харрикейн" in rounds[0] and "carried" not in aa.load(rec["id"])


def test_an_instruction_reaches_a_running_round(monkeypatch):
    rec = _agent(tab_id="4")
    agent_bus.register("tab:4")
    aa._running[rec["id"]] = 1.0
    aa.correct(rec["id"], "Stop thinning the wing; compare with the drawing first")
    msgs = agent_bus.poll(aa.uid_of(rec["id"]))
    assert msgs and msgs[0]["kind"] == "correction" and "compare with the drawing" in msgs[0]["text"]


def test_only_caroline_cancels(monkeypatch):
    from app.plugins import akinakes_agents_plugin as plugin

    rec = _agent()
    other = _agent(name="Publisher")
    monkeypatch.setattr(plugin, "_caller", lambda: (other["id"], pseudo_tab.pseudo_tab_id("4", other["id"])))
    out = asyncio.run(plugin.agent_send({"text": "stop", "to": rec["id"], "cancel": True}, None))
    assert "Only Caroline" in str(out)


# --- an agent writes to its own tab -------------------------------------------

def test_an_agent_writes_to_its_own_tab_and_to_no_other():
    rec = _agent(tab_id="4")
    for tab in ("tab:1", "tab:4"):
        agent_bus.register(tab)
    sent = aa.send(aa.uid_of(rec["id"]), "Hurricane v1 ready, overlays attached", to="tab:4")
    assert sent["recipient"] == "tab:4"
    assert aa.send(aa.uid_of(rec["id"]), "a question", to="owner")["recipient"] == "tab:4"
    with pytest.raises(ValueError, match="own Caroline tab"):
        aa.send(aa.uid_of(rec["id"]), "hello", to="tab:1")
    assert aa.send("tab:1", "from Caroline", to="tab:4")["recipient"] == "tab:4"   # tabs are not limited


def test_bus_sends_are_never_the_owners_own():
    for tool in ("agent_send", "agent_ask_owner", "agent_request_agent"):
        assert send_identity.resolve(tool, {"to": "owner", "text": "report"}, "ws") == send_identity.ASSISTANT_OWN
