"""Akinakes agents (app/akinakes_agents.py; PLAN-AKINAKES-AGENTS section 3): the record, the stop, the delete, and what
wakes an agent. The rounds themselves (pseudo_tab sessions) are not started here."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app import agent_bus, akinakes_agents as aa, pseudo_tab, workspace_dir as ws


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    agent_bus._conn = None
    monkeypatch.setattr(pseudo_tab, "_activity_blocked", None)
    monkeypatch.setattr(pseudo_tab, "_activity_engine", None)
    monkeypatch.setattr(pseudo_tab, "_activity_observer", None)
    monkeypatch.setattr(pseudo_tab, "_activity_silent", None)
    monkeypatch.setattr(pseudo_tab, "_round_result_hook", None)
    yield tmp_path
    if agent_bus._conn is not None:
        agent_bus._conn.close()
        agent_bus._conn = None


def _agent(**kw):
    kw.setdefault("name", "Mustang modeller")
    kw.setdefault("purpose", "Keep the P-51D LoD up to date")
    return aa.create(kw.pop("name"), kw.pop("purpose"), **kw)


def test_create_writes_the_folder_and_registers_on_the_bus(env):
    rec = _agent(domains=["Ferret", " ferret "], idle_s=5)
    folder = env / "akinakes_agents" / rec["id"]
    assert (folder / "agent.json").is_file() and (folder / "journal.md").is_file()
    assert (folder / "memory").is_dir() and (folder / "workspace").is_dir()
    assert rec["domains"] == ["ferret"] and rec["idleS"] == aa.MIN_IDLE_S and rec["state"] == "active"
    assert aa.uid_of(rec["id"]) in agent_bus.members()


def test_create_refuses_missing_name_purpose_or_unknown_mode():
    with pytest.raises(ValueError):
        aa.create("", "x")
    with pytest.raises(ValueError):
        aa.create("n", "  ")
    with pytest.raises(ValueError):
        aa.create("n", "p", mode="gpt9")


def test_update_changes_only_what_the_owner_may_change():
    rec = _agent()
    aa.update(rec["id"], purpose="New purpose", mode="sw", idleS=120)
    got = aa.load(rec["id"])
    assert got["purpose"] == "New purpose" and got["mode"] == "sw" and got["idleS"] == 120
    with pytest.raises(ValueError):
        aa.update(rec["id"], progress={})


def test_delete_removes_the_folder_the_identity_and_the_tombstone(env):
    rec = _agent(domains=["ferret"])
    uid = aa.uid_of(rec["id"])
    assert aa.delete(rec["id"]) is True
    assert not (env / "akinakes_agents" / rec["id"]).exists()
    assert uid not in agent_bus.members()
    assert aa.load(rec["id"]) is None and aa.is_deleted(rec["id"])
    aa.save({**rec})  # a deleted agent is never written back
    assert not (env / "akinakes_agents" / rec["id"] / "agent.json").exists()
    assert aa.delete(rec["id"]) is False


def test_suspended_and_stopped_agents_are_blocked_and_resume_lifts_it():
    rec = _agent()
    assert aa.blocked(rec["id"]) is False
    aa.suspend(rec["id"])
    assert aa.blocked(rec["id"]) is True and aa.load(rec["id"])["state"] == "suspended"
    aa.resume(rec["id"])
    assert aa.blocked(rec["id"]) is False
    aa.stop_everything()
    assert aa.blocked(rec["id"]) is True
    aa.resume_everything()
    assert aa.blocked(rec["id"]) is False


def test_the_gate_ignores_other_activities():
    assert aa.blocked("sa-something") is False
    assert aa.blocked("reminder-1") is False


def test_a_new_agent_is_due_for_its_first_round_and_then_waits_for_the_idle_interval():
    rec = _agent(idle_s=600)
    now = aa._now()
    reasons, resume = aa._due(aa.load(rec["id"]), now)
    assert reasons == ["idle check: is there work for you?"] and resume is False
    aa.save({**aa.load(rec["id"]), "lastRoundEndIso": aa._iso(now)})
    assert aa._due(aa.load(rec["id"]), now + timedelta(seconds=60)) is None
    reasons, _ = aa._due(aa.load(rec["id"]), now + timedelta(seconds=601))
    assert reasons == ["idle check: is there work for you?"]


def test_a_bus_message_wakes_the_agent_at_once_and_suspend_holds_it():
    rec = _agent(idle_s=600)
    aa.save({**aa.load(rec["id"]), "lastRoundEndIso": aa._iso()})
    agent_bus.register("tab:1")
    agent_bus.publish("tab:1", "pick this up", to=aa.uid_of(rec["id"]))
    reasons, _ = aa._due(aa.load(rec["id"]), aa._now())
    assert reasons == ["messages on the bus"]
    aa.suspend(rec["id"])
    assert aa._due(aa.load(rec["id"]), aa._now()) is None


def test_a_calendar_event_wakes_the_agent_once():
    rec = _agent()
    when = (aa._now() - timedelta(minutes=1)).isoformat(timespec="seconds")
    aa.add_calendar_event(rec["id"], "check the Play Console review", when)
    reasons, _ = aa._due(aa.load(rec["id"]), aa._now())
    assert reasons == ["calendar event: check the Play Console review"]
    aa.save({**aa.load(rec["id"]), "lastRoundEndIso": aa._iso()})
    assert aa._due(aa.load(rec["id"]), aa._now()) is None


def test_a_round_cut_off_by_a_restart_is_resumed_from_its_point():
    rec = _agent()
    fresh = aa.load(rec["id"])
    fresh["progress"]["inRound"] = True
    aa.save(fresh)
    reasons, resume = aa._due(aa.load(rec["id"]), aa._now())
    assert resume is True and reasons == ["resumed from the point it was at"]


def test_the_owner_question_goes_over_the_bus_to_the_owners_tab_once():
    rec = _agent(tab_id="2")
    agent_bus.register("tab:2")
    assert aa.ask_owner(rec["id"], "Pay the €25 invoice?") .startswith("handed to the owner's tab over the bus")
    assert agent_bus.pending("tab:2") == 1
    assert aa.ask_owner(rec["id"], "pay the €25 invoice?") == "already handed to the owner"
    assert agent_bus.pending("tab:2") == 1


def test_rows_show_the_state_of_each_card():
    waiting = _agent(name="A")
    paused = _agent(name="B")
    aa.suspend(paused["id"])
    by_name = {r["name"]: r for r in aa.rows()["rows"]}
    assert by_name["A"]["state"] == "waiting" and by_name["B"]["state"] == "suspended"
    assert aa.detail(waiting["id"])["agent"]["name"] == "A"
    assert aa.detail("ak-missing") is None


def test_the_agent_runs_on_its_own_engine_not_its_tabs(env):
    from app.durability import load_chat_mode, save_chat_mode
    rec = _agent(mode="openai")
    aa.install_hooks()
    save_chat_mode(str(env), "1", "sw")
    pseudo = pseudo_tab.pseudo_tab_id("1", rec["id"])
    pseudo_tab.sync_pseudo_tab_engine(str(env), "1", pseudo)
    assert load_chat_mode(str(env), pseudo) == "openai"
    other = pseudo_tab.pseudo_tab_id("1", "r-reminder")
    pseudo_tab.sync_pseudo_tab_engine(str(env), "1", other)
    assert load_chat_mode(str(env), other) == "sw"           # a reminder still follows its tab


def test_the_monologue_keeps_what_it_says_and_which_tools_it_calls():
    rec = _agent()
    aa.install_hooks()
    pseudo_tab._observe(rec["id"], "text", "Looking at the new P-51 meshes")
    pseudo_tab._observe(rec["id"], "tool", "rocat_tab_open")
    pseudo_tab._observe("r-other", "text", "not an agent")
    kinds = [(m["kind"], m["text"]) for m in aa.monologue(rec["id"])]
    assert kinds == [("text", "Looking at the new P-51 meshes"), ("tool", "rocat_tab_open")]
    assert pseudo_tab._is_silent(rec["id"]) and not pseudo_tab._is_silent("r-other")


def test_its_own_memory_saves_recalls_and_forgets():
    rec = _agent()
    a = aa.memory_save(rec["id"], "The Corvette C4 LoD0 has 210k triangles")
    aa.memory_save(rec["id"], "Play Console account is IT Partners Solutions")
    hits = aa.memory_recall(rec["id"], "corvette triangles")
    assert [h["id"] for h in hits] == [a["id"]]
    assert aa.memory_forget(rec["id"], a["id"]) and len(aa.memory_all(rec["id"])) == 1


def test_a_repeating_calendar_event_moves_on_instead_of_firing_again():
    rec = _agent()
    past = (datetime.now().astimezone() - timedelta(seconds=30)).isoformat()
    event = aa.add_calendar_event(rec["id"], "weekly check", past, every_s=3600)
    now = datetime.now().astimezone()
    assert aa._due_events(aa.load(rec["id"]), now) == ["calendar event: weekly check"]
    kept = aa.load(rec["id"])["calendar"]
    assert kept[0]["id"] == event["id"] and aa._parse_iso(kept[0]["atIso"]) > now
    assert aa._due_events(aa.load(rec["id"]), now) == []


def test_send_finds_the_agent_by_name_and_the_owner_tab():
    a = _agent(name="Publisher")
    b = _agent(name="Modeller")
    agent_bus.register("tab:1")
    sent = aa.send(aa.uid_of(a["id"]), "LoD ready?", to="modeller")
    assert sent["recipient"] == aa.uid_of(b["id"])
    sent = aa.send(aa.uid_of(a["id"]), "Need a decision", to="owner")
    assert sent["recipient"] == "tab:1"
    with pytest.raises(ValueError):
        aa.send(aa.uid_of(a["id"]), "hello", to="nobody")


def test_the_tab_pump_puts_bus_messages_into_the_tabs_dialogue():
    got = []

    class Tab:
        ended = False

        def inject_proactive(self, text, **_kw):
            got.append(text)
            return True

    aa._get_target, aa._list_tabs = (lambda tab: Tab() if tab == "1" else None), (lambda: ["1", "1-bg-x"])
    try:
        aa._pump_tabs()
        assert "tab:1" in agent_bus.members() and "tab:1-bg-x" not in agent_bus.members()
        rec = _agent()
        aa.ask_owner(rec["id"], "Publish the release?")
        aa._pump_tabs()
        assert len(got) == 1 and "Publish the release?" in got[0] and "[Agent bus]" in got[0]
        aa._pump_tabs()
        assert len(got) == 1                                 # handed over once
    finally:
        aa._get_target = aa._list_tabs = None


def test_stop_everything_also_holds_reminders_and_a_cancelled_one_stays_blocked(monkeypatch):
    from app import activity_spend
    monkeypatch.setattr(activity_spend, "is_reminder", lambda activity: activity == "r-1")
    assert not aa.blocked("r-1")
    aa.stop_everything()
    assert aa.blocked("r-1") and not aa.blocked("sub-agent-report")
    aa.resume_everything()
    assert not aa.blocked("r-1")


def test_a_round_result_counts_the_spend_and_settles_the_record():
    from app import activity_spend
    rec = _agent()
    with aa._lock:
        r = aa.load(rec["id"])
        r["progress"]["inRound"] = True
        aa.save(r)
    aa.on_round_result(rec["id"], {"total_cost_usd": 0.5})
    r = aa.load(rec["id"])
    assert not r["progress"]["inRound"] and r["lastRoundEndIso"]
    assert activity_spend.ledger()[rec["id"]]["rounds"] == 1


def test_standing_agents_are_carried_over_with_their_notebook_schedule_and_spend(env):
    import json
    from app import activity_spend
    old = env / "standing_agents" / "sa-abc"
    old.mkdir(parents=True)
    (old / "record.json").write_text(json.dumps({
        "id": "sa-abc", "title": "Mail watcher", "brief": "Answer mail about the yacht", "corrections": [{"atIso": "x", "text": "only weekdays"}],
        "parent": None, "tabId": "2", "run": {"mode": "cron", "cron": "0 0 9 * * *", "lastRoundEndIso": None},
        "progress": {"round": 7}}), encoding="utf-8")
    (old / "notebook.md").write_text("# Notebook\n\n## 2026-12-01 -- step: x\nReplied to Ivan\n", encoding="utf-8")
    activity_spend.add("sa-abc", rounds=3, usd=1.0, pia=10.0)
    moved = aa.migrate_standing_agents()
    assert len(moved) == 1 and moved[0][0] == "sa-abc"
    rec = aa.load(moved[0][1])
    assert rec["name"] == "Mail watcher" and rec["purpose"] == "Answer mail about the yacht" and rec["tabId"] == "2"
    assert rec["corrections"][0]["text"] == "only weekdays" and rec["round"] == 7
    assert rec["calendar"] and rec["calendar"][0]["everyS"] == 86400
    assert any("Replied to Ivan" in f["text"] for f in aa.memory_all(rec["id"]))
    assert activity_spend.ledger()[rec["id"]]["rounds"] == 3 and "sa-abc" not in activity_spend.ledger()
    assert not (env / "standing_agents").exists()
    assert aa.migrate_standing_agents() == []
