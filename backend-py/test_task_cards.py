"""The card of a task (app/task_cards.py). Run: python -m pytest test_task_cards.py -q"""

import pytest

from app import task_cards as tc, workspace_dir as ws


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    return tmp_path


def test_the_owners_words_stay_as_he_wrote_them_and_answers_keep_their_question():
    card = tc.create("1", "Титаник", "Сделай модель  Титаника", criteria="совпадает с чертежом")
    tc.add_words(card["id"], "трубы светлее")
    tc.set_state(card["id"], tc.WAITING_OWNER, question={"at": "x", "text": "С людьми?"})
    tc.add_words(card["id"], "да")
    text = tc.full_text(tc.load(card["id"]))
    assert "Сделай модель  Титаника" in text and "трубы светлее" in text
    assert "(answering your question: С людьми?) да" in text
    assert [w["text"] for w in tc.ungiven(tc.load(card["id"]))] == ["трубы светлее", "да"]


def test_words_that_came_after_a_start_stay_ungiven():
    card = tc.create("1", "t", "do")
    tc.add_words(card["id"], "one")
    given = tc.ungiven(tc.load(card["id"]))
    tc.add_words(card["id"], "two")
    tc.mark_given(card["id"], given)
    assert [w["text"] for w in tc.ungiven(tc.load(card["id"]))] == ["two"]


def test_order_urgent_then_important_then_old():
    a = tc.create("1", "a", "a", importance=0.2)
    b = tc.create("1", "b", "b", importance=0.9)
    c = tc.create("1", "c", "c", importance=0.1, urgent=True)
    assert [x["id"] for x in tc.all_open()] == [c["id"], b["id"], a["id"]]


def test_a_closed_task_is_kept_and_never_opens_again_an_agents_routine_goes(folder):
    task, duty = tc.create("1", "t", "do"), tc.create("1", "d", "idle", kind=tc.DUTY, agent="ak-x")
    for card in (task, duty):
        tc.set_state(card["id"], tc.DONE)
    assert tc.load(task["id"])["state"] == tc.DONE and tc.load(duty["id"]) is None
    assert tc.set_state(task["id"], tc.QUEUED)["state"] == tc.DONE
    assert tc.all_open() == [] and [c["id"] for c in tc.closed_of_tab("1")] == [task["id"]]
    assert not (folder / "task_cards" / duty["id"]).exists()


def test_a_send_that_went_or_may_have_gone_is_not_made_again_by_a_later_session():
    card = tc.create("1", "t", "write to Ivan")
    args = {"to": "ivan@example.com", "text": "hello"}
    tc.change(card["id"], starts=1)
    assert tc.begin_action(card["id"], "email_send", args) is None
    tc.end_action(card["id"], "email_send", args, ok=True)
    assert tc.begin_action(card["id"], "email_send", args) is None        # the same session means it
    tc.end_action(card["id"], "email_send", args, ok=True)
    tc.change(card["id"], starts=2)
    assert "already made" in tc.begin_action(card["id"], "email_send", args)
    other = {"to": "ivan@example.com", "text": "second"}
    assert tc.begin_action(card["id"], "email_send", other) is None
    assert "outcome is not known" in tc.begin_action(card["id"], "email_send", other)
    failed = {"to": "x"}
    tc.begin_action(card["id"], "email_send", failed)
    tc.end_action(card["id"], "email_send", failed, ok=False)
    assert tc.begin_action(card["id"], "email_send", failed) is None


def test_ids_from_outside_reach_nothing_else():
    assert tc.load("../x") is None and tc.load("tk-../../x") is None and tc.load("") is None


@pytest.mark.parametrize("level,places", [("light", [0, 0]), ("strongest", [2, 1])])
def test_the_level_is_a_place_on_any_ladder(level, places):
    assert [tc.rung_of(level, 3), tc.rung_of(level, 2)] == places


def test_on_the_loop_cards_are_read_from_memory(monkeypatch):
    from pathlib import Path

    card = tc.create("1", "t", "do it")
    closed = tc.create("1", "old", "done long ago")
    tc.set_state(closed["id"], tc.DONE)
    tc.reset_for_tests()
    assert [c["id"] for c in tc.all_open()] == [card["id"]]             # from the disk, once

    def no_disk(*_a, **_k):
        raise AssertionError("the disk was read")

    monkeypatch.setattr(Path, "read_text", no_disk)
    monkeypatch.setattr(Path, "iterdir", no_disk)
    tc.note_step(card["id"], "one", "two")
    assert tc.load(card["id"])["next"] == "two" and tc.open_of_tab("1") and [c["id"] for c in tc.closed_of_tab("1")] == [closed["id"]]
