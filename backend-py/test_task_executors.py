"""Who does the tasks and how they come back (app/task_executors.py, the agents' rounds of app/akinakes_agents.py).
Run: python -m pytest test_task_executors.py -q"""

import asyncio

import pytest

from app import agent_bus, akinakes_agents as aa, limit_pauses, pseudo_tab, task_cards as tc, task_executors as te, task_model
from app.plugins import tasks_plugin as plugin
from task_kit import Work, World


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    yield world
    world.close()


def task(title="Titanic", **kw):
    return tc.create("1", title, kw.pop("words", f"make {title}"), **kw)


def agent(name="Modeller", idle=False, **kw):
    rec = aa.create(name, "3D models", **kw)
    if not idle:
        aa.save({**aa.load(rec["id"]), "lastRoundEndIso": aa._iso()})
    return aa.load(rec["id"])


async def call(monkeypatch, fn, tab, **args):
    monkeypatch.setattr(plugin, "get_tab_id", lambda: tab)
    return await fn(args, None)


def state(card):
    return tc.load(card["id"])["state"]


def test_each_task_has_a_session_of_its_own_and_its_words(w):
    async def go():
        a, b = task("Titanic"), task("Letter")
        await w.step()
        assert state(a) == state(b) == tc.WORKING and len(Work.made) == 2
        assert "make Titanic" in w.work(a["id"]).prompts[0] and "make Letter" not in w.work(a["id"]).prompts[0]
        from app import agent_registry

        assert set(agent_registry.running(str(w.folder), "1")) == {a["id"], b["id"]}
    asyncio.run(go())


def test_a_result_goes_to_the_dialogue_which_accepts_it(w, monkeypatch):
    async def go():
        card = task()
        await w.step()
        work = w.work(card["id"])
        out = await call(monkeypatch, plugin.task_result, work.tab_id, text="Model is in D:/x.glb", files=["D:/x.glb"])
        assert "Handed in" in out["text"]
        await work.says("done")
        await work.ends()
        await w.step()
        assert state(card) == tc.ACCEPTANCE and w.work(card["id"]) is None
        assert len(w.tabs["1"].notes) == 1 and "D:/x.glb" in w.tabs["1"].notes[0] and task_model.is_note(w.tabs["1"].notes[0])
        await call(monkeypatch, plugin.task_accept, "1", task=card["id"])
        await w.step()
        assert state(card) == tc.DONE and len(w.tabs["1"].notes) == 1
    asyncio.run(go())


def test_a_returned_result_goes_on_in_the_same_session_and_the_second_return_raises_the_model(w):
    async def go():
        card = task(level="light")
        for n in range(1, 3):
            await w.step()
            work = w.work(card["id"])
            te.hand_in(card["id"], "done")
            await work.ends()
            te.send_back(card["id"], f"funnel {n} is wrong")
        await w.step()
        work = w.work(card["id"])
        assert work.resumed == Work.made[0].session_id and "funnel 2 is wrong" in work.prompts[0] and "HOW YOU WORK" not in work.prompts[0]
        assert tc.load(card["id"])["level"] == "strongest" and tc.load(card["id"])["raised"]
    asyncio.run(go())


def test_every_result_handed_in_reaches_the_check_however_often_it_was_sent_back(w):
    async def go():
        card = task()
        for n in range(1, 6):
            await w.step()
            te.hand_in(card["id"], f"version {n}")
            await w.work(card["id"]).ends()
            await w.step()
            assert f"version {n}" in w.tabs["1"].notes[-1]
            te.send_back(card["id"], "not yet")
    asyncio.run(go())


def test_a_question_waits_and_the_answer_brings_the_work_back(w, monkeypatch):
    async def go():
        a, b = task("A"), task("B")
        await w.step()
        for card in (a, b):
            await call(monkeypatch, plugin.task_ask, w.work(card["id"]).tab_id, question=f"Which colour of {card['title']}?")
            await w.work(card["id"]).ends()
        await w.step(3)
        assert [n for n in w.tabs["1"].notes if "Which colour" in n].__len__() == 1       # one question at a time
        te.say(a["id"], "red")
        await w.step(2)
        assert "red" in w.work(a["id"]).prompts[0] and "Which colour of A" in w.work(a["id"]).prompts[0]
        assert len(w.tabs["1"].notes) == 2 and "Which colour of B" in w.tabs["1"].notes[1]
    asyncio.run(go())


def test_words_go_into_the_running_turn_at_once_and_a_cancel_cuts_it_off(w):
    async def go():
        card = task()
        await w.step()
        work = w.work(card["id"])
        assert "at once" in te.say(card["id"], "make it blue") and "make it blue" in work.prompts[-1]
        te.cancel(card["id"])
        assert work.stopped and work.ended and state(card) == tc.CANCELLED
        await work.ends()                       # what it still says is nobody's
        await w.step()
        assert w.work(card["id"]) is None and w.tabs["1"].notes == []
    asyncio.run(go())


def test_words_said_into_a_turn_that_was_ending_are_given_again(w, monkeypatch):
    async def go():
        card = task()
        await w.step()
        now = {"t": 50.0}
        monkeypatch.setattr(te.time, "monotonic", lambda: now["t"])
        await w.work(card["id"]).says("working")
        now["t"] = 60.0
        te.say(card["id"], "blue")
        await w.work(card["id"]).ends()
        await w.step()
        assert "blue" in w.work(card["id"]).prompts[0]
    asyncio.run(go())


def test_an_end_without_a_word_is_asked_once_and_then_taken_as_the_result(w):
    async def go():
        card = task()
        await w.step()
        await w.work(card["id"]).says("half")
        await w.work(card["id"]).ends()
        await w.step()
        assert "without task_result" in w.work(card["id"]).prompts[0]
        await w.work(card["id"]).says("all of it")
        await w.work(card["id"]).ends()
        assert state(card) == tc.ACCEPTANCE and tc.load(card["id"])["result"]["text"] == "all of it"
    asyncio.run(go())


def test_a_session_with_work_in_the_background_is_kept(w, monkeypatch):
    async def go():
        from app import agent_registry

        card = task()
        await w.step()
        work = w.work(card["id"])
        agent_registry.register(str(w.folder), work.tab_id, "bash-1", "render", "local_bash", None)
        await work.ends()
        assert w.work(card["id"]) is work and "render" in work.notes[0] and state(card) == tc.WORKING
        agent_registry.finish(str(w.folder), work.tab_id, "bash-1", "completed")
        te.hand_in(card["id"], "rendered")
        await work.ends()
        assert w.work(card["id"]) is None and state(card) == tc.ACCEPTANCE
    asyncio.run(go())


def test_failing_turns_are_tried_again_and_nothing_of_it_goes_to_the_chat(w):
    async def go():
        card = task()
        for _ in range(3):
            await w.step()
            await w.work(card["id"]).ends(is_error=True)
            tc.change(card["id"], retryAfter=None)
        tc.change(card["id"], retryAfter=te._iso_in(60))
        await w.step(2)
        assert state(card) == tc.QUEUED and w.tabs["1"].notes == []
    asyncio.run(go())


def test_a_task_that_needs_another_waits_for_it(w):
    async def go():
        first = task("first")
        second = task("second", after=first["id"])
        await w.step()
        assert state(second) == tc.QUEUED
        te.cancel(first["id"])
        await w.step()
        assert state(second) == tc.WORKING
    asyncio.run(go())


def test_stop_holds_the_tasks_of_the_tab_until_the_owners_word(w):
    async def go():
        w.tabs["2"] = type(w.tabs["1"])("2")
        mine, other = task("mine"), tc.create("2", "other", "other")
        await w.step()
        assert te.stop_of_tab("1") == 1
        await w.step(3)
        assert state(mine) == tc.WAITING_OWNER and state(other) == tc.WORKING and w.tabs["1"].notes == []
        te.say(mine["id"], "go on")
        await w.step()
        assert state(mine) == tc.WORKING
    asyncio.run(go())


def test_stop_everything_and_going_on(w):
    async def go():
        card = task()
        await w.step()
        aa.stop_everything()
        await w.step(2)
        assert w.work(card["id"]) is None and state(card) == tc.QUEUED
        aa.resume_everything()
        await w.step()
        assert state(card) == tc.WORKING
    asyncio.run(go())


def test_a_closed_tabs_tasks_go_on_as_the_first_tabs(w):
    async def go():
        w.tabs["2"] = type(w.tabs["1"])("2")
        card = tc.create("2", "t", "do")
        await w.step()
        del w.tabs["2"]
        te.tab_closed("2")
        await w.step()
        assert tc.load(card["id"])["tab"] == "1" and state(card) == tc.WORKING and w.work(card["id"]).tab_id.startswith("1-bg-")
    asyncio.run(go())


def test_a_task_moved_to_another_mode_goes_on_there_from_its_card(w):
    async def go():
        card = task()
        await w.step()
        tc.note_step(card["id"], "hull is done", "funnels")
        te.move(card["id"], "sw")
        await w.step()
        work = w.work(card["id"])
        assert work.mode == "sw" and work.resumed is None and "hull is done" in work.prompts[0] and "funnels" in work.prompts[0]
    asyncio.run(go())


# ---------------------------------------------------------------- agents

def test_an_agent_takes_its_tasks_one_by_one_each_in_its_session(w):
    async def go():
        rec = agent()
        a, b = task("A", agent=rec["id"]), task("B", agent=rec["id"])
        await w.step()
        work = w.work(rec["id"])
        assert state(a) == tc.WORKING and state(b) == tc.QUEUED and "THIS ROUND IS ONE TASK" in work.prompts[0]
        assert task_model.card_of_tab(work.tab_id)["id"] == a["id"]
        te.hand_in(a["id"], "A is ready")
        await work.ends()
        await w.step()
        second = w.work(rec["id"])
        assert state(a) == tc.ACCEPTANCE and state(b) == tc.WORKING and second.resumed is None
        te.send_back(a["id"], "wrong scale")
        te.hand_in(b["id"], "B is ready")
        await second.ends()
        await w.step()
        third = w.work(rec["id"])
        assert third.resumed == work.session_id and "wrong scale" in third.prompts[0]
    asyncio.run(go())


def test_an_urgent_task_goes_first_at_the_next_written_step(w, monkeypatch):
    async def go():
        rec = agent()
        slow = task("slow", agent=rec["id"])
        await w.step()
        urgent = task("urgent", agent=rec["id"], urgent=True)
        work = w.work(rec["id"])
        out = await call(monkeypatch, plugin.task_step, work.tab_id, done="hull", next="deck")
        assert "urgent" in out["text"]
        await asyncio.sleep(0.01)
        await w.step()
        assert state(urgent) == tc.WORKING and state(slow) == tc.QUEUED
        te.hand_in(urgent["id"], "ok")
        await w.work(rec["id"]).ends()
        await w.step()
        assert state(slow) == tc.WORKING and w.work(rec["id"]).resumed == work.session_id and "deck" in w.work(rec["id"]).prompts[0]
    asyncio.run(go())


def test_an_agents_own_matter_goes_on_in_its_session_while_it_is_unfinished(w, monkeypatch):
    async def go():
        rec = agent()
        aa.send("tab:1", "model the Hurricane", to=rec["id"])
        await w.step()
        work = w.work(rec["id"])
        assert "model the Hurricane" in work.prompts[0] and "PURPOSE:" in work.prompts[0]
        await call(monkeypatch, plugin.task_step, work.tab_id, next="the wings")
        await work.ends()
        aa.send("tab:1", "the 1940 one", to=rec["id"])
        await w.step()
        second = w.work(rec["id"])
        assert second.resumed == work.session_id and "1940" in second.prompts[0] and "PURPOSE:" not in second.prompts[0]
        await call(monkeypatch, plugin.task_result, second.tab_id, text="built")
        await second.ends()
        assert tc.open_of_agent(rec["id"]) == []
        aa.send("tab:1", "now a Spitfire", to=rec["id"])
        await w.step()
        assert w.work(rec["id"]).resumed is None
    asyncio.run(go())


def test_a_regular_duty_is_a_short_task_of_its_own(w):
    async def go():
        rec = agent(idle=True)
        await w.step()
        assert [c["kind"] for c in tc.open_of_agent(rec["id"])] == [tc.DUTY]
        await w.work(rec["id"]).ends()
        assert tc.open_of_agent(rec["id"]) == [] and w.tabs["1"].notes == []
    asyncio.run(go())


def test_a_suspended_agent_starts_its_task_when_it_is_switched_on(w):
    async def go():
        from app import task_router

        rec = agent()
        aa.suspend(rec["id"])
        card, standing = task_router.new_task("1", "T", "make it", agent_id=rec["id"])
        await w.step(2)
        assert state(card) == tc.WAITING_OWNER and "suspended" in standing and Work.made == [] and w.tabs["1"].notes == []
        aa.resume(rec["id"])
        await w.step()
        assert state(card) == tc.WORKING
        aa.delete(rec["id"])                                       # the agent goes, the owner's task does not
        await w.step()
        assert tc.load(card["id"])["agent"] is None and state(card) == tc.WORKING and w.work(card["id"]) is not None
    asyncio.run(go())


def test_a_task_taken_from_its_agent_goes_on_without_it(w):
    async def go():
        rec = agent()
        card = task(agent=rec["id"])
        await w.step()
        session = w.work(rec["id"]).session_id
        te.move(card["id"], "worker")
        await w.step()
        assert w.work(rec["id"]) is None and w.work(card["id"]).resumed == session      # it knows all the agent knew
    asyncio.run(go())


def test_a_failed_start_loses_neither_the_matter_nor_its_messages(w, monkeypatch):
    async def go():
        rec = agent()
        aa.send("tab:1", "pick this up", to=rec["id"])
        real = Work.inject_proactive
        monkeypatch.setattr(Work, "inject_proactive", lambda *a, **k: False)
        await w.step()
        monkeypatch.setattr(Work, "inject_proactive", real)
        for c in tc.open_of_agent(rec["id"]):
            tc.change(c["id"], retryAfter=None)
        await w.step()
        assert "pick this up" in w.work(rec["id"]).prompts[0]
    asyncio.run(go())


# ---------------------------------------------------------------- the tools

def test_a_worker_reaches_only_its_own_task(w, monkeypatch):
    async def go():
        a, b = task("A"), task("B")
        await w.step()
        tab = w.work(a["id"]).tab_id
        for fn in (plugin.task_cancel, plugin.task_accept, plugin.task_message, plugin.task_start):
            assert (await call(monkeypatch, fn, tab, task=b["id"], text="x", title="t", words="w")).get("is_error")
        assert "TASK " + a["id"] in (await call(monkeypatch, plugin.task_show, tab))["text"]
        assert (await call(monkeypatch, plugin.task_step, "1", done="x")).get("is_error")
        assert (await call(monkeypatch, plugin.task_cancel, "2", task=a["id"])).get("is_error")       # another tab's
    asyncio.run(go())


def test_new_words_reach_the_work_with_its_written_step(w, monkeypatch):
    async def go():
        card = task()
        await w.step()
        tc.add_words(card["id"], "and a mast")
        out = await call(monkeypatch, plugin.task_step, w.work(card["id"]).tab_id, done="hull")
        assert "and a mast" in out["text"] and tc.ungiven(tc.load(card["id"])) == []
    asyncio.run(go())
