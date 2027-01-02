"""What breaks off work does not lose it: a restart, the end of a limit, another account, each amid three tasks (two workers
and an agent), in each of the three modes. Everything is pretended. Run: python -m pytest test_task_failures.py -q"""

import asyncio

import pytest

from app import akinakes_agents as aa, limit_pauses, task_cards as tc, task_executors as te
from task_kit import ENGINE, Work, World

MODES = sorted(ENGINE)


@pytest.fixture(params=MODES)
def w(request, tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, request.param)
    yield world
    world.close()


async def three(w):
    """Two workers and an agent at work, each with a step written."""
    rec = aa.create("Modeller", "3D models", mode=w.mode)
    aa.save({**aa.load(rec["id"]), "lastRoundEndIso": aa._iso()})
    cards = [tc.create("1", "ship", "make the ship", mode=w.mode, importance=0.9), tc.create("1", "letter", "write the letter", mode=w.mode),
             tc.create("1", "plane", "make the plane", mode=w.mode, agent=rec["id"])]
    await w.step()
    assert states(cards) == [tc.WORKING] * 3
    for card in cards:
        tc.note_step(card["id"], f"first part of {card['title']}", f"second part of {card['title']}")
    return cards, [cards[0]["id"], cards[1]["id"], rec["id"]]


def states(cards):
    return [tc.load(c["id"])["state"] for c in cards]


def sessions(w, who):
    return [w.work(a) for a in who]


def test_a_restart_takes_every_task_up_in_its_own_session(w):
    async def go():
        cards, who = await three(w)
        before = [s.session_id for s in sessions(w, who)]
        args = {"to": "x", "text": "hello"}
        tc.begin_action(cards[1]["id"], "email_send", args)            # it was going out when the process died
        w.boot()
        await w.step(2)
        assert states(cards) == [tc.WORKING] * 3
        assert [s.resumed for s in sessions(w, who)] == before
        assert all("second part" in s.prompts[0] for s in sessions(w, who))
        assert "OUTCOME NOT KNOWN" in w.work(cards[1]["id"]).prompts[0]
        assert "not known" in tc.begin_action(cards[1]["id"], "email_send", args)
        assert w.tabs["1"].notes == []                                 # the owner hears nothing of it
    asyncio.run(go())


def test_a_restart_before_a_session_was_kept_starts_from_the_card(w):
    async def go():
        cards, who = await three(w)
        for path in w.folder.glob("tab-session-*.json"):
            path.unlink()
        from app import file_mirror

        for s in sessions(w, who):
            from app.durability import clear_tab_session_id

            clear_tab_session_id(str(w.folder), s.tab_id, engine=None)
        w.boot()
        await w.step(2)
        assert all(s.resumed is None and "first part" in s.prompts[0] and "make the" in s.prompts[0] or "write the" in s.prompts[0]
                   for s in sessions(w, who))
    asyncio.run(go())


def test_the_end_of_the_limit_is_not_said_in_the_chat_asked_by_one_and_the_work_goes_on_by_itself(w):
    async def go():
        cards, who = await three(w)
        before = [s.session_id for s in sessions(w, who)]
        for s in sessions(w, who):
            await s.meets_limit()
        assert states(cards) == [tc.WAITING_LIMIT] * 3 and sessions(w, who) == [None] * 3
        made = len(Work.made)
        await w.step(3, later=30)
        assert len(Work.made) == made                                  # nobody asks before its time
        await w.step(3, later=90)
        assert len(Work.made) == made + 1                              # one asks
        await Work.made[-1].meets_limit()
        await w.step(2, later=90)
        assert len(Work.made) == made + 2
        limit_pauses.answered(w.mode)
        await w.step()
        assert len(Work.made) == made + 3                              # then one per step
        await w.step(2)
        assert states(cards) == [tc.WORKING] * 3 and [s.resumed for s in sessions(w, who)] == before
        assert w.tabs["1"].notes == []
    asyncio.run(go())


def test_the_pause_holds_over_a_restart_and_only_its_mode(w):
    async def go():
        cards, who = await three(w)
        for s in sessions(w, who):
            await s.meets_limit()
        w.boot()
        other = next(m for m in MODES if m != w.mode)
        free = tc.create("1", "free", "of another mode", mode=other)
        await w.step()
        assert tc.load(free["id"])["state"] == tc.WORKING
        assert sum(1 for s in Work.made if s.mode == w.mode) == 1 and states(cards).count(tc.WORKING) == 1
    asyncio.run(go())


def test_another_account_lets_the_waiting_work_go_on_in_its_own_sessions(w):
    async def go():
        cards, who = await three(w)
        before = [s.session_id for s in sessions(w, who)]
        for s in sessions(w, who):
            await s.meets_limit()
        w.accounts[w.mode] = f"{w.mode}-B"                              # signed in as another, no sign-out in between
        await w.step(4)
        assert states(cards) == [tc.WORKING] * 3 and not limit_pauses.paused(w.mode)
        assert [s.resumed for s in sessions(w, who)] == before          # all they know is with them
        assert w.tabs["1"].restarts == 1                               # the dialogue's process reads the new sign-in
    asyncio.run(go())


def test_work_that_runs_goes_over_to_the_new_account_at_its_next_step(w):
    async def go():
        cards, who = await three(w)
        w.accounts[w.mode] = f"{w.mode}-B"
        await w.step()
        old = sessions(w, who)
        assert states(cards) == [tc.WORKING] * 3 and all(not s.ended for s in old)
        for card in cards:
            tc.note_step(card["id"], "one more", "the last part")
            assert te.at_step(card["id"])
        await asyncio.sleep(0.01)
        await w.step(2)
        assert all(s.ended for s in old) and states(cards) == [tc.WORKING] * 3
        assert all(s.resumed == o.session_id and "the last part" in s.prompts[0] for s, o in zip(sessions(w, who), old))
    asyncio.run(go())


def test_money_gone_holds_everything_and_its_return_lets_it_go(w, monkeypatch):
    async def go():
        cards, who = await three(w)
        reason = {"text": "no piastres"}
        monkeypatch.setattr("app.plugins.sw_api.get_funds_exhausted_reason", lambda: reason["text"])

        async def funds():
            return not reason["text"]

        monkeypatch.setattr("app.topup_gate.has_funds", funds)
        for s in sessions(w, who):
            await s.ends(is_error=True)
        await w.step(2, later=90)
        assert states(cards) == [tc.WAITING_LIMIT] * 3 and sessions(w, who) == [None] * 3
        reason["text"] = ""
        await w.step(4)
        assert states(cards) == [tc.WORKING] * 3
    asyncio.run(go())


def test_a_task_moved_to_another_engine_is_given_the_record_of_its_earlier_session(w):
    async def go():
        from app.durability import session_transcript_path

        card = tc.create("1", "t", "do it", mode=w.mode)
        await w.step()
        old = w.work(card["id"])
        record = session_transcript_path(str(w.folder), old.session_id)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text('{"type": "user"}\n', encoding="utf-8")
        te.move(card["id"], next(m for m in MODES if m != w.mode))
        await w.step(2)
        new = w.work(card["id"])
        assert new.resumed is None and str(record) in new.prompts[0]
        record.unlink()
    asyncio.run(go())
