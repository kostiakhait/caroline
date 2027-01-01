"""What becomes of the owner's message (app/task_router.py), how it reaches the dialogue (_route_task), which model its turn
stands on (the ladder), and that nothing is sent twice (app/operations.py). Every judge is pretended.
Run: python -m pytest test_task_router.py -q"""

import asyncio

import pytest

from app import akinakes_agents as aa, claude_ladder as cl, memory_advisor, operations, pseudo_tab, task_cards as tc, task_executors as te
from app import task_model as tm, task_router as tr
from app.chat_session_mixins.engine_lifecycle import EngineLifecycleMixin
from app.chat_session_mixins.ladder import LadderMixin
from app.microagents import task_model as level_judge, task_route as route_judge
from task_kit import ENGINE, World


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.asked = []

    def judge(**verdict):
        async def ask(_name, _module, data):
            world.asked.append(data)
            if not verdict or "message" not in data:
                return None
            assert route_judge.verify_task_route(data, verdict) is None
            return verdict

        monkeypatch.setattr(tr, "_ask", ask)

    world.judge = judge
    memory_advisor._last_route.clear()
    yield world
    world.close()


def task(title="Titanic", **kw):
    return tc.create("1", title, kw.pop("words", f"make {title}"), **kw)


def state(card):
    return tc.load(card["id"])["state"]


def route(text, **kw):
    return tr.route("1", text, **kw)


def only_card():
    cards = tc.open_of_tab("1")
    assert len(cards) == 1
    return cards[0]


# ---------------------------------------------------------------- the message

def test_a_new_task_is_started_at_once_with_the_owners_words_and_what_memory_knows(w):
    async def go():
        w.judge(action="new", title="Titanic model", criteria="Four funnels", why="work")
        out = await route("Make me the Titanic", context="He likes brass", attachments=[])
        card = only_card()
        assert out.handed and "do NONE of it here" in out.note and tm.is_note(out.note)
        assert card["words"][0]["text"] == "Make me the Titanic" and card["criteria"] == "Four funnels" and card["mode"] == "claude"
        await w.step()
        assert state(card) == tc.WORKING and "He likes brass" in w.work(card["id"]).prompts[0]
    asyncio.run(go())


def test_talk_stays_in_the_dialogue(w):
    async def go():
        w.judge(action="talk")
        assert await route("What is the capital of Peru?") == tr.Routed() and tc.open_of_tab("1") == []
    asyncio.run(go())


def test_without_a_verdict_the_dialogue_works_as_it_always_did(w):
    async def go():
        w.judge()
        assert await route("Make me the Titanic") == tr.Routed() and tc.open_of_tab("1") == []
    asyncio.run(go())


def test_a_clarification_goes_into_the_running_work(w):
    async def go():
        a, b = task("A"), task("B")
        await w.step()
        w.judge(action="clarify", task_id=b["id"])
        out = await route("make it blue")
        assert out.handed and "make it blue" in w.work(b["id"]).prompts[-1] and len(w.work(a["id"]).prompts) == 1
    asyncio.run(go())


def test_go_on_is_said_to_those_who_wait_for_a_word(w):
    async def go():
        a, b = task("A"), task("B")
        await w.step()
        te.stop_of_tab("1")
        c = task("C")
        await w.step()
        w.judge(action="clarify", task_id="*")
        await route("go on")
        await w.step()
        assert state(a) == state(b) == tc.WORKING and len(w.work(c["id"]).prompts) == 1
    asyncio.run(go())


def test_a_cancel_cuts_the_work_off_and_says_what_cannot_be_taken_back(w):
    async def go():
        card, other = task("letters"), task("B")
        await w.step()
        tc.begin_action(card["id"], "email_send", {"to": "x"})
        tc.end_action(card["id"], "email_send", {"to": "x"}, ok=True)
        w.judge(action="cancel", task_id=card["id"])
        out = await route("forget the letters")
        assert state(card) == tc.CANCELLED and state(other) == tc.WORKING and out.handed and "email_send" in out.note
    asyncio.run(go())


def test_how_it_goes_is_answered_from_the_card_and_nothing_is_disturbed(w):
    async def go():
        card = task()
        await w.step()
        tc.note_step(card["id"], "the hull is ready", "funnels")
        w.judge(action="progress", task_id=card["id"])
        out = await route("how is it?")
        assert not out.handed and "the hull is ready" in out.note and len(w.work(card["id"]).prompts) == 1
    asyncio.run(go())


def test_an_unclear_word_is_asked_about_and_given_to_nobody(w):
    async def go():
        a, b = task("A"), task("B")
        await w.step()
        w.judge(action="unclear")
        out = await route("the other colour")
        assert out.handed and "one short question" in out.note and all(len(w.work(c["id"]).prompts) == 1 for c in (a, b))
    asyncio.run(go())


def test_an_objection_to_a_closed_task_is_new_work_that_knows_the_old(w):
    async def go():
        old = task("plane")
        tc.note_step(old["id"], "wings of 1941", files=["D:/plane.glb"])
        tc.set_state(old["id"], tc.DONE)
        w.judge(action="new", task_id=old["id"], title="Correct the wings", criteria="wings of 1940")
        await route("the wings are wrong")
        card = only_card()
        assert card["id"] != old["id"] and "D:/plane.glb" in card["context"]
    asyncio.run(go())


def test_a_message_given_again_after_a_restart_makes_no_second_task(w):
    async def go():
        w.judge(action="new", title="Titanic", criteria="c")
        await route("Make me the Titanic")
        out = await route("Make me the Titanic", resumed=True)
        assert out.handed and "already taken" in out.note and only_card() and len(w.asked) >= 1
        await route("Make me the Titanic")                       # said anew by the owner it is the judge's to tell
        assert len(tc.open_of_tab("1")) == 2
    asyncio.run(go())


def test_a_part_of_a_message_of_several_tasks_is_that_part_only_with_the_files(w):
    async def go():
        memory_advisor._last_route["1"] = {"matter": "ship", "text": "make the ship", "importance": 0.9}
        w.judge(action="new", title="ship", criteria="c")
        await route("make the ship and write a letter")
        card = only_card()
        assert card["words"][0]["text"] == "make the ship" and card["matter"] == "ship" and card["importance"] == 0.9
    asyncio.run(go())


# ---------------------------------------------------------------- who does it

def _agent(**kw):
    rec = aa.create("Modeller", "3D models", **kw)
    aa.save({**aa.load(rec["id"]), "lastRoundEndIso": aa._iso()})
    return rec


def test_a_task_of_an_agents_goes_to_it_in_its_own_mode_and_waits_its_turn(w):
    async def go():
        rec = _agent(mode="sw")
        first = tc.create("1", "first", "x", agent=rec["id"], mode="sw")
        await w.step()
        w.judge(action="new", title="second", criteria="c", agent_id=rec["id"])
        out = await route("make the second")
        card = next(c for c in tc.open_of_tab("1") if c["id"] != first["id"])
        assert card["agent"] == rec["id"] and card["mode"] == "sw" and '"first"' in out.note and "task_urgent" in out.note
        await w.step()
        assert state(card) == tc.QUEUED
    asyncio.run(go())


def test_a_suspended_agents_work_is_asked_about_and_started_by_nobody(w):
    async def go():
        rec = _agent()
        aa.suspend(rec["id"])
        w.judge(action="new", title="ship", criteria="c", agent_id=rec["id"])
        out = await route("make the ship")
        await w.step(2)
        card = only_card()
        assert state(card) == tc.WAITING_OWNER and "suspended" in out.note and w.work(card["id"]) is None
        te.move(card["id"], "worker")
        await w.step()
        assert state(card) == tc.WORKING and w.work(card["id"]) is not None
    asyncio.run(go())


def test_the_judge_may_name_only_what_exists():
    given = {"message": "m", "open": [{"id": "tk-1"}], "closed": [{"id": "tk-2"}], "agents": [{"id": "ak-1"}]}
    bad = [{"action": "x"}, {"action": "clarify"}, {"action": "clarify", "task_id": "tk-2"}, {"action": "cancel", "task_id": "tk-9"},
           {"action": "new", "title": "", "criteria": "c"}, {"action": "new", "title": "t", "criteria": ""},
           {"action": "new", "title": "t", "criteria": "c", "agent_id": "ak-9"}, {"action": "new", "title": "t", "criteria": "c", "after": "tk-2"}]
    good = [{"action": "talk"}, {"action": "manage"}, {"action": "clarify", "task_id": "*"}, {"action": "progress", "task_id": "tk-2"},
            {"action": "new", "title": "t", "criteria": "c", "agent_id": "ak-1", "after": "tk-1", "task_id": "tk-2"}]
    assert all(route_judge.verify_task_route(given, v) for v in bad) and not any(route_judge.verify_task_route(given, v) for v in good)
    assert route_judge.verify_task_route({"message": "m"}, {"action": "cancel", "task_id": "*"})
    assert level_judge.verify_task_model({}, {"level": "huge", "why": "x"}) and not level_judge.verify_task_model({}, {"level": "light", "why": "x"})
    for agent, data in ((route_judge, {**given, "dialogue": ["a {b}"]}), (level_judge, {"task": "{x}"})):
        assert all(a.build_prompt(data, None) for a in agent.llm_agents())


# ---------------------------------------------------------------- into the turn

class Tab(EngineLifecycleMixin):
    tab_id, headless, pending_is_real_user, _turn_handed = "1", False, True, False


def item(text):
    return {"memory_advice_for": text, "attachments": [], "message": {"message": {"content": [{"type": "text", "text": text}]}}}


def texts(i):
    return [c["text"] for c in i["message"]["message"]["content"]]


def test_what_memory_found_goes_with_the_work_and_not_into_the_dialogue(w):
    async def go():
        w.judge(action="new", title="ship", criteria="c")
        tab, i = Tab(), item("make the ship")
        assert await tab._route_task(i, [], ["KNOWN"]) and tab._turn_handed and i["task_turn"]
        assert len(texts(i)) == 2 and "KNOWN" not in "".join(texts(i)) and "KNOWN" in only_card()["context"]
    asyncio.run(go())


def test_the_dialogue_sees_its_tasks_again_only_when_they_changed(w):
    async def go():
        card = task()
        w.judge(action="talk")
        tab, first, second = Tab(), item("hello"), item("and you?")
        assert not await tab._route_task(first, [], []) and card["id"] in texts(first)[1]
        assert not await tab._route_task(second, [], []) and len(texts(second)) == 1
        tc.set_state(card["id"], tc.DONE)
        third = item("x")
        await tab._route_task(third, [], [])
        assert "None of your tasks" in texts(third)[1]
    asyncio.run(go())


def test_a_failure_of_the_routing_leaves_the_message_as_it_was(w, monkeypatch):
    async def go():
        async def fails(*_a, **_k):
            raise RuntimeError("x")

        monkeypatch.setattr(tr, "route", fails)
        i = item("make")
        assert not await Tab()._route_task(i, [], []) and len(texts(i)) == 1
        background = Tab()
        background.headless = True
        assert not await background._route_task(i, [], [])
    asyncio.run(go())


# ---------------------------------------------------------------- the model

class Client:
    def __init__(self):
        self.models = []

    async def set_model(self, model):
        self.models.append(model)


class Turns(LadderMixin):
    def __init__(self, folder, tab="1"):
        self.tab_id, self.workspace_dir, self.headless = tab, str(folder), pseudo_tab.is_pseudo_tab_id(tab)
        self.engine_kind, self.engine_sw = ENGINE["claude"]
        self.client, self.queue, self._queue_event = Client(), [], asyncio.Event()

    async def turn(self, text, real=False, **kw):
        self._ladder = None
        await self._ladder_before_yield({"message": {"message": {"content": text}}, "memory_advice_for": text if real else None, **kw})
        return self._ladder


@pytest.fixture
def ladder(w, monkeypatch):
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, provider: None)
    monkeypatch.delenv("CAROLINE_NO_LADDER", raising=False)
    return w


def test_no_turn_of_a_task_changes_its_model(ladder):
    async def go():
        for level, model in (("light", cl.RUNGS[0]), ("strongest", cl.RUNGS[-1])):
            card = task(level=level)
            s = Turns(ladder.folder, pseudo_tab.pseudo_tab_id("1", card["id"]))
            for text in ("the work", "[Internal: a check found it unfinished]", "the user added: make it blue"):
                turn = await s.turn(text)
                assert turn.model == model and turn.hold is not None
            assert set(s.client.models) <= {model}
    asyncio.run(go())


def test_the_dialogue_keeps_its_model_and_a_handed_turn_is_not_raised(ladder):
    async def go():
        s = Turns(ladder.folder)
        seen = {(await s.turn(t, real=True)).model for t in ("hi", "a very hard question of engineering", "ok")}
        assert len(seen) == 1
        handed = await s.turn("make the ship", real=True, task_turn=True)
        assert handed.handed and handed.is_top and not s._ladder_task_decides()
    asyncio.run(go())


def test_a_tasks_model_rises_once_to_the_strongest_and_a_new_session_keeps_it(ladder):
    async def go():
        card = task(level="light")
        tab = pseudo_tab.pseudo_tab_id("1", card["id"])
        s = Turns(ladder.folder, tab)
        turn = await s.turn("work")
        assert turn.rungs == (cl.RUNGS[0], cl.RUNGS[-1]) and s._ladder_task_decides()
        turn.next_rung("stuck")
        assert await s._ladder_set_turn_model(turn) and tc.load(card["id"])["raised"]["why"]
        again = await Turns(ladder.folder, tab).turn("go on")
        assert again.rungs == (cl.RUNGS[-1],)
    asyncio.run(go())


# ---------------------------------------------------------------- nothing twice

def test_a_send_is_written_before_and_after_and_never_repeated_by_the_next_session(w, monkeypatch):
    async def go():
        async def free(*_a, **_k):
            return None

        monkeypatch.setattr(operations, "check_send_action", free)
        card = task()
        tab = pseudo_tab.pseudo_tab_id("1", card["id"])
        monkeypatch.setattr(operations, "get_tab_id", lambda: tab)
        sent = []

        async def send(args, _progress):
            seen = tc.load(card["id"])["actions"][-1]
            sent.append((args["to"], seen["state"]))
            if args["to"] == "broken":
                raise TimeoutError("the line broke")
            if args["to"] == "wrong":
                raise ValueError("no such address")
            return {"text": "ok"}

        async def call(to):
            try:
                return await operations.dispatch("email", "email_send", send, {"to": to, "text": "hello"}, wait_to_end=True)
            except Exception:  # noqa: BLE001
                return {"status": "error"}

        assert operations._guarded_action("email_send")
        for to in ("a", "broken", "wrong"):
            await call(to)
        assert [s for _t, s in sent] == ["started"] * 3
        assert [a["state"] for a in tc.load(card["id"])["actions"]] == ["done", "started", "failed"]
        tc.change(card["id"], starts=5)                         # another session has taken it up
        refused = [await call(to) for to in ("a", "broken", "wrong")]
        assert "already made" in refused[0]["error"] and "not known" in refused[1]["error"]
        assert [t for t, _s in sent] == ["a", "broken", "wrong", "wrong"]
    asyncio.run(go())


def test_sends_outside_a_task_are_as_before(w, monkeypatch):
    monkeypatch.setattr(operations, "get_tab_id", lambda: "1")
    assert operations._done_once_in_task("1", "email_send") == "" and operations._done_once_in_task(None, "email_send") == ""
