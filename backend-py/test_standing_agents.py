"""Standing agents and the reliable stop (app/standing_agents.py; PLAN-CAROLINE-QA part C, stages C1-C5 and C4a).

After Delete, and after Stop everything, nothing of that agent (its children, that reminder) reaches the model again:
checked with a round running, with a round waiting out a usage cap, and across a restart. Fake sessions stand for the
model: every inject_proactive is a model turn.
Run: python -m pytest test_standing_agents.py -q -p no:cacheprovider"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app import agent_claims, permission_policy, pseudo_tab, standing_agents
from app import workspace_dir as ws
from app.plugins import scheduler_plugin


class FakeSession:
    def __init__(self, tab_id):
        self.tab_id = tab_id
        self.turns: list[str] = []
        self.ended = False
        self.disposed = False
        self.stopped = False
        self.api_retry_timer = None
        self.one_shot_followup_timer = None

    def inject_proactive(self, text, suppress_narration=True, **_kw):
        if self.ended:
            return False
        self.turns.append(text)
        return True

    def stop(self):
        self.stopped = True
        self.api_retry_timer = None
        self.one_shot_followup_timer = None

    def dispose(self):
        self.disposed = True
        self.ended = True


class Target:
    def __init__(self):
        self.notes: list[str] = []

    async def deliver_relayed_reply(self, text, task=None, is_voice=False, **_kw):
        self.notes.append(text)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(scheduler_plugin, "WORKSPACE_DIR", str(tmp_path))
    created: list[FakeSession] = []

    async def fake_start(real_tab_id, pseudo_id, get_target_session):
        s = FakeSession(pseudo_id)
        created.append(s)
        return s

    monkeypatch.setattr(pseudo_tab, "_start_pseudo_session", fake_start)
    monkeypatch.setattr(pseudo_tab, "sync_pseudo_tab_engine", lambda *a: None)
    monkeypatch.setattr(pseudo_tab, "clear_tab_session_id", lambda *a, **k: None)
    monkeypatch.setattr(pseudo_tab, "_mark_awaiting_retry", lambda *a: None)
    monkeypatch.setattr(pseudo_tab, "_remember_last_report", lambda *a: None)
    from app import memory_turns
    monkeypatch.setattr(memory_turns, "start_service_turn", lambda *a: None)
    target = Target()
    standing_agents._get_target = lambda _tab: target
    pseudo_tab.set_activity_blocked(standing_agents.blocked)
    pseudo_tab._pseudo_sessions.clear()
    pseudo_tab._pseudo_sessions_starting.clear()
    standing_agents._running.clear()
    yield {"sessions": created, "target": target, "dir": tmp_path}
    pseudo_tab.set_activity_blocked(None)
    pseudo_tab._pseudo_sessions.clear()
    pseudo_tab._pseudo_sessions_starting.clear()
    standing_agents._running.clear()
    standing_agents._get_target = None


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def tick_until_round(agent_id, sessions):
    """Two ticks: the first creates the session, the second injects the round."""
    before = sum(len(s.turns) for s in sessions)
    for _ in range(3):
        await standing_agents.tick()
        await settle()
        if sum(len(s.turns) for s in sessions) > before:
            return
    raise AssertionError("no round started")


def turns_of(sessions, activity_id):
    return sum(len(s.turns) for s in sessions if pseudo_tab.activity_id_from_pseudo(s.tab_id) == activity_id)


def restart():
    """What survives a restart is the workspace: the process's own state goes."""
    for pseudo_id in list(pseudo_tab._pseudo_sessions):
        pseudo_tab._pseudo_sessions.pop(pseudo_id)
    pseudo_tab._pseudo_sessions_starting.clear()
    standing_agents._running.clear()


async def result(agent_id, cost=0.0, error=False):
    pseudo_id = pseudo_tab.pseudo_tab_id("1", agent_id)
    send = pseudo_tab._make_pseudo_session_send("1", pseudo_id, standing_agents._get_target)
    await send({"type": "sdk_message", "message": {"type": "assistant", "message": {"content": [{"type": "text", "text": "done a step"}]}}})
    await send({"type": "sdk_message", "message": {"type": "result", "total_cost_usd": cost, "is_error": error, "subtype": "error" if error else "success"}})
    await settle()


# ------------------------------------------------------------------ C1: record, loop, the same point

def test_rounds_run_each_in_its_own_session_and_the_notebook_carries_over(env):
    async def run():
        a = standing_agents.create("Watch the test folder and tell me about new files.", "folder")
        await tick_until_round(a["id"], env["sessions"])
        standing_agents.append_note(a["id"], "Saw 3 files.", step="listed")
        await result(a["id"], cost=0.01)
        assert env["sessions"][0].disposed
        standing_agents._parse_iso  # noqa: B018
        rec = standing_agents.load(a["id"])
        rec["run"]["lastRoundEndIso"] = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat()
        standing_agents.save(rec)
        await tick_until_round(a["id"], env["sessions"])
        assert len(env["sessions"]) == 2                       # a fresh session per round
        assert "Saw 3 files." in env["sessions"][1].turns[0]   # the notebook is what carries over
        assert standing_agents.load(a["id"])["progress"]["round"] == 2
    asyncio.run(run())


def test_a_round_cut_by_a_restart_goes_on_from_the_same_point(env):
    async def run():
        a = standing_agents.create("Long task", "long")
        await tick_until_round(a["id"], env["sessions"])
        standing_agents.append_note(a["id"], "half done", step="step 4 of 9")
        restart()
        await tick_until_round(a["id"], env["sessions"])
        resumed = env["sessions"][-1].turns[-1]
        assert "go on from the point" in resumed and "step 4 of 9" in resumed
        assert standing_agents.load(a["id"])["progress"]["round"] == 1   # the same round, not a new one
    asyncio.run(run())


def test_a_cron_agent_keeps_its_schedule_and_missed_periods_are_not_made_up(env):
    async def run():
        a = standing_agents.create("Daily", "daily", cron="0 0 9 * * *")
        rec = standing_agents.load(a["id"])
        rec["run"]["nextDueIso"] = (datetime.now().astimezone() - timedelta(days=3)).isoformat()   # off for three days
        standing_agents.save(rec)
        restart()
        await tick_until_round(a["id"], env["sessions"])
        await result(a["id"])
        for _ in range(3):
            await standing_agents.tick()
            await settle()
        assert turns_of(env["sessions"], a["id"]) == 1          # one round, not three
        assert standing_agents._parse_iso(standing_agents.load(a["id"])["run"]["nextDueIso"]) > datetime.now().astimezone()
    asyncio.run(run())


# ------------------------------------------------------------------ C4a: the reliable stop

@pytest.mark.parametrize("case", ["running", "waiting_on_cap", "restart_after"])
def test_after_delete_nothing_of_the_tree_reaches_the_model(env, case):
    async def run():
        parent = standing_agents.create("Parent task", "parent")
        child = standing_agents.create("Child task", "child", parent=parent["id"])
        agent_claims.claim("mail:1", child["id"])
        await tick_until_round(parent["id"], env["sessions"])
        assert turns_of(env["sessions"], parent["id"]) == 1 and turns_of(env["sessions"], child["id"]) == 1
        if case == "waiting_on_cap":
            for s in env["sessions"]:
                s.api_retry_timer = object()
        counted = len(env["sessions"]), sum(len(s.turns) for s in env["sessions"])
        ids = standing_agents.delete(parent["id"])
        assert set(ids) == {parent["id"], child["id"]}
        assert all(s.stopped and s.disposed for s in env["sessions"])
        assert all(s.api_retry_timer is None for s in env["sessions"])
        assert agent_claims.holder("mail:1") is None
        # A late event of the cut round is dropped and starts nothing.
        await result(parent["id"])
        if case == "restart_after":
            restart()
        for _ in range(4):
            await standing_agents.tick()
            await settle()
        assert (len(env["sessions"]), sum(len(s.turns) for s in env["sessions"])) == counted
        assert standing_agents.all_agents() == []
    asyncio.run(run())


def test_a_stale_copy_does_not_bring_a_deleted_agent_back(env):
    async def run():
        a = standing_agents.create("Task", "t")
        record = (env["dir"] / "standing_agents" / a["id"] / "record.json").read_text(encoding="utf-8")
        standing_agents.delete(a["id"])
        path = env["dir"] / "standing_agents" / a["id"] / "record.json"
        path.parent.mkdir(parents=True)
        path.write_text(record, encoding="utf-8")              # a restore from an old copy
        restart()
        for _ in range(3):
            await standing_agents.tick()
            await settle()
        assert env["sessions"] == []
        assert standing_agents.load(a["id"]) is None
        assert pseudo_tab.get_or_create_pseudo_session_sync("1", a["id"], lambda _t: None) is None
    asyncio.run(run())


def write_reminder(rid, due):
    scheduler_plugin._save_reminders([{"id": rid, "dueAtIso": due.isoformat(), "note": "check mail", "fired": False,
                                       "priority": "priority", "cron": "0 0 * * * *", "eventType": "user", "tabId": "1"}])


@pytest.mark.parametrize("case", ["running", "waiting_on_cap", "restart_after"])
def test_stop_everything_cuts_agents_and_reminders_and_starts_nothing(env, case):
    async def run():
        a = standing_agents.create("Task", "t")
        await tick_until_round(a["id"], env["sessions"])
        write_reminder("rem1", datetime.now().astimezone())
        pseudo_tab.get_or_create_pseudo_session_sync("1", "rem1", lambda _t: None)
        await settle()
        rem = pseudo_tab._pseudo_sessions[pseudo_tab.pseudo_tab_id("1", "rem1")]
        rem.inject_proactive("reminder turn")
        if case == "waiting_on_cap":
            for s in env["sessions"]:
                s.one_shot_followup_timer = object()
        counted = sum(len(s.turns) for s in env["sessions"]), len(env["sessions"])
        killed = standing_agents.stop_everything()
        assert killed == {"agents": 1, "reminders": 1}
        assert all(s.stopped and s.disposed for s in env["sessions"])
        if case == "restart_after":
            restart()
        for _ in range(3):
            await standing_agents.tick()
            await settle()
        assert pseudo_tab.get_or_create_pseudo_session_sync("1", "rem1", lambda _t: None) is None   # the due check gets nothing
        assert (sum(len(s.turns) for s in env["sessions"]), len(env["sessions"])) == counted
        assert standing_agents.load(a["id"]) is not None                                         # nothing deleted
        assert [r for r in scheduler_plugin._load_reminders() if r["id"] == "rem1"][0].get("awaitingRetry")
        standing_agents.resume_everything()
        await tick_until_round(a["id"], env["sessions"])
        assert "go on from the point" in env["sessions"][-1].turns[-1]
    asyncio.run(run())


def test_cancel_reminder_cuts_its_running_firing(env):
    async def run():
        write_reminder("rem2", datetime.now().astimezone())
        pseudo_tab.get_or_create_pseudo_session_sync("1", "rem2", lambda _t: None)
        await settle()
        session = pseudo_tab._pseudo_sessions[pseudo_tab.pseudo_tab_id("1", "rem2")]
        session.api_retry_timer = object()                    # waiting out the cap with its 90 s retry
        await scheduler_plugin.cancel_reminder({"id": "rem2"}, None)
        assert session.stopped and session.disposed and session.api_retry_timer is None
        assert pseudo_tab.get_or_create_pseudo_session_sync("1", "rem2", lambda _t: None) is None
    asyncio.run(run())


def test_a_finished_agent_and_its_children_are_removed(env):
    async def run():
        a = standing_agents.create("Do it once", "once")
        standing_agents.create("Helper", "helper", parent=a["id"])
        await tick_until_round(a["id"], env["sessions"])
        standing_agents.request_finish(a["id"], "all done")
        await result(a["id"])
        assert standing_agents.all_agents() == []
        assert any("finished" in n for n in env["target"].notes)
    asyncio.run(run())


def test_a_correction_reaches_the_agent_in_a_round_of_its_own_and_stays_in_its_brief(env):
    async def run():
        a = standing_agents.create("Daily", "daily", cron="0 0 9 * * *")
        standing_agents.correct(a["id"], "pause until Monday")
        await tick_until_round(a["id"], env["sessions"])
        turn = env["sessions"][-1].turns[-1]
        assert "correction: pause until Monday" in turn and "pause until Monday" in turn.split("CORRECTIONS")[1]
        assert standing_agents.load(a["id"])["corrections"][0]["text"] == "pause until Monday"
        assert standing_agents.load(a["id"])["pendingWake"] == []
    asyncio.run(run())


def test_the_list_shows_every_agent_and_reminder_with_its_spend(env):
    async def run():
        a = standing_agents.create("Task", "t")
        standing_agents.create("Sub", "sub", parent=a["id"])
        write_reminder("rem3", datetime.now().astimezone() + timedelta(hours=1))
        await tick_until_round(a["id"], env["sessions"])
        await result(a["id"], cost=0.5)
        text = standing_agents.overview()
        assert f"agent {a['id']}" in text and "  - agent" in text and "reminder rem3" in text
        assert "1 rounds, 800 PIA ($0.50)" in text                # 0.5 USD x 1.6 x 1000
    asyncio.run(run())


def test_a_failed_round_is_reported_once(env):
    async def run():
        a = standing_agents.create("Task", "t")
        await tick_until_round(a["id"], env["sessions"])
        await result(a["id"], error=True)
        assert sum("failed" in n for n in env["target"].notes) == 1
    asyncio.run(run())


# ------------------------------------------------------------------ C2: the two bans, claims

def test_an_agent_never_sends_as_the_owner_nor_spends(env):
    own = {"action_type": "communication", "sender_identity": "user_own", "explicitly_instructed_by_user": True}
    money = {"action_type": "money", "explicitly_instructed_by_user": True, "action_summary": "Pay the invoice"}
    caroline = {"action_type": "communication", "sender_identity": "assistant_own"}
    assert permission_policy.send_block_reason(own, approved=True, final_text_reason=None, final_text_checked=True, standing_agent=True)
    reason = permission_policy.send_block_reason(money, approved=True, standing_agent=True)
    assert reason and "agent_ask_owner" in reason
    assert permission_policy.send_block_reason(caroline, approved=False, standing_agent=True) is None


def test_money_tools_are_blocked_in_an_agent_session(env):
    from app import operations
    from app.session_context import set_tab_id
    a = standing_agents.create("Task", "t")
    set_tab_id(pseudo_tab.pseudo_tab_id("1", a["id"]))
    assert operations._standing_agent_of(pseudo_tab.pseudo_tab_id("1", a["id"])) == a["id"]
    assert operations._standing_agent_of("1") is None


def test_one_owner_of_each_item_including_the_main_flow(env):
    assert agent_claims.claim("mail:42", "sa-one") == (True, "sa-one")
    assert agent_claims.claim("mail:42", agent_claims.MAIN) == (False, "sa-one")
    assert agent_claims.claim("mail:43", agent_claims.MAIN) == (True, "main")
    assert agent_claims.claim("mail:43", "sa-two") == (False, "main")
    assert agent_claims.release_all("sa-one") == 1
    assert agent_claims.claim("mail:42", "sa-two") == (True, "sa-two")


def test_the_financial_question_reaches_the_main_dialogue_once(env):
    async def run():
        a = standing_agents.create("Task", "t")
        standing_agents.ask_owner(a["id"], "Pay 20 EUR for the domain?")
        standing_agents.ask_owner(a["id"], "Pay 20 EUR for the domain?")
        await settle()
        assert sum("Pay 20 EUR" in n for n in env["target"].notes) == 1
    asyncio.run(run())


# ------------------------------------------------------------------ C5: waking by events

def test_a_watch_wakes_the_agent_on_a_change_within_one_poll(env, tmp_path):
    async def run():
        folder = tmp_path / "watched"
        folder.mkdir()
        a = standing_agents.create("React to new files", "w")
        standing_agents.set_run(a["id"], "watch")
        standing_agents.add_watch(a["id"], "folder", str(folder), interval_s=30)
        await standing_agents.tick()                           # the baseline
        await settle()
        assert env["sessions"] == []
        (folder / "new.txt").write_text("x", encoding="utf-8")
        rec = standing_agents.load(a["id"])
        rec["watches"][0]["lastCheckIso"] = None
        standing_agents.save(rec)
        await tick_until_round(a["id"], env["sessions"])
        assert "changed" in env["sessions"][-1].turns[-1]
    asyncio.run(run())


def test_a_mail_an_agent_answered_is_not_answered_by_the_main_flow_and_back(env):
    from app.session_context import set_tab_id
    a = standing_agents.create("Answer mail on the topic", "mail")
    set_tab_id(pseudo_tab.pseudo_tab_id("1", a["id"]))
    assert agent_claims.claim_mail_reply("<m1@x>") is None              # the agent answers m1
    assert agent_claims.claim_mail_reply("<m1@x>") is None              # and may answer in it again
    set_tab_id("1")
    assert "standing agent" in agent_claims.claim_mail_reply("<M1@x>")  # the main flow does not
    assert agent_claims.claim_mail_reply("<m2@x>") is None              # the main flow answers m2
    set_tab_id(pseudo_tab.pseudo_tab_id("1", a["id"]))
    assert "main dialogue" in agent_claims.claim_mail_reply("<m2@x>")   # the agent does not
    set_tab_id(None)
