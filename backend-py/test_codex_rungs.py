"""The rungs of a Codex tab's model ladder (app/codex_rungs.py, app/microagents/codex_rung_assign.py) and the Codex
stall restart (chat_session_mixins/ladder.py). Run: python -m pytest test_codex_rungs.py -q"""

import asyncio

import pytest

from app import codex_rungs as cr
from app.microagents import codex_rung_assign as cra
from test_claude_ladder import Session, result_msg, run, simple_item, tool_wire, user_item, verdicts

LIST = [
    {"model": "m-fast", "description": "Fast and affordable model for easier tasks.", "hidden": False},
    {"model": "m-sol", "description": "Go-to model for coding and everyday work.", "hidden": False},
    {"model": "m-astra", "description": "Our most capable model.", "hidden": False},
    {"model": "m-review", "description": "Approval review model.", "hidden": True},
]


def assigner(*answers):
    calls, queue = [], list(answers)

    async def assign(catalog, previous):
        calls.append(([m["id"] for m in catalog], previous))
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return assign, calls


# --- the list --------------------------------------------------------------------------

def test_catalog_leaves_hidden_models_out_and_is_ordered():
    catalog = cr.catalog_of(LIST)
    assert [m["id"] for m in catalog] == ["m-astra", "m-fast", "m-sol"]
    assert cr.signature(catalog) != cr.signature(cr.catalog_of(LIST[:2]))


def test_ladder_uses_the_claude_words():
    assert [m for m, _ in cr.ladder(("a", "b", "c"))] == ["a", "b", "c"]
    assert all(good for _, good in cr.ladder(("a", "b", "c")))


# --- resolve -----------------------------------------------------------------------------

def test_first_choice_is_stored_and_told(tmp_path):
    assign, calls = assigner((("m-fast", "m-sol", "m-astra"), "by the descriptions"))
    res = run(cr.resolve(str(tmp_path), LIST, assign))
    assert res.rungs == ("m-fast", "m-sol", "m-astra") and "m-fast → m-sol → m-astra" in res.note
    assert calls == [(["m-astra", "m-fast", "m-sol"], None)]
    again = run(cr.resolve(str(tmp_path), LIST, assigner()[0]))       # same list: not asked again, nothing told
    assert again.rungs == res.rungs and again.note == ""


def test_changed_list_is_chosen_again_and_the_change_told(tmp_path):
    run(cr.resolve(str(tmp_path), LIST, assigner((("m-fast", "m-sol", "m-astra"), ""))[0]))
    new_list = LIST + [{"model": "m-astra-2", "description": "Our most capable model.", "hidden": False}]
    assign, calls = assigner((("m-fast", "m-sol", "m-astra-2"), "newer"))
    res = run(cr.resolve(str(tmp_path), new_list, assign))
    assert res.rungs == ("m-fast", "m-sol", "m-astra-2")
    assert calls[0][1] == ("m-fast", "m-sol", "m-astra")
    assert "strongest: m-astra → m-astra-2" in res.note and "cheap" not in res.note.split("(")[1]


def test_same_rungs_on_a_changed_list_are_not_told(tmp_path):
    run(cr.resolve(str(tmp_path), LIST, assigner((("m-fast", "m-sol", "m-astra"), ""))[0]))
    new_list = LIST + [{"model": "m-other", "description": "Visual model.", "hidden": False}]
    res = run(cr.resolve(str(tmp_path), new_list, assigner((("m-fast", "m-sol", "m-astra"), ""))[0]))
    assert res.rungs == ("m-fast", "m-sol", "m-astra") and res.note == ""


def test_a_bad_or_failed_choice_keeps_the_old_rungs_while_they_exist(tmp_path):
    run(cr.resolve(str(tmp_path), LIST, assigner((("m-fast", "m-sol", "m-astra"), ""))[0]))
    new_list = LIST + [{"model": "m-new", "description": "x", "hidden": False}]
    for answer in (RuntimeError("down"), (None, "no runtime"), (("m-fast", "m-fast", "m-astra"), ""), (("nope", "m-sol", "m-astra"), "")):
        res = run(cr.resolve(str(tmp_path), new_list, assigner(answer)[0]))
        assert res.rungs == ("m-fast", "m-sol", "m-astra") and res.note == ""


def test_a_vanished_rung_without_a_new_choice_turns_the_ladder_off_and_is_told_once(tmp_path):
    run(cr.resolve(str(tmp_path), LIST, assigner((("m-fast", "m-sol", "m-astra"), ""))[0]))
    shorter = [m for m in LIST if m["model"] != "m-astra"]
    res = run(cr.resolve(str(tmp_path), shorter, assigner((None, "down"))[0]))
    assert res.rungs is None and "m-astra" in res.note
    again = run(cr.resolve(str(tmp_path), shorter, assigner((None, "down"))[0]))
    assert again.rungs is None and again.note == ""


def test_no_list_keeps_what_was_chosen(tmp_path):
    assert run(cr.resolve(str(tmp_path), None)).rungs is None
    run(cr.resolve(str(tmp_path), LIST, assigner((("m-fast", "m-sol", "m-astra"), ""))[0]))
    assert run(cr.resolve(str(tmp_path), None)).rungs == ("m-fast", "m-sol", "m-astra")


# --- the microagent -----------------------------------------------------------------------

def test_verify_assignment():
    inp = {"models": cr.catalog_of(LIST)}
    ok = {"cheap": "m-fast", "main": "m-sol", "strong": "m-astra", "why": "descriptions"}
    assert cra.verify_rung_assign(inp, ok) is None
    assert cra.verify_rung_assign(inp, {**ok, "strong": "m-review"})          # hidden: not in the list given
    assert cra.verify_rung_assign(inp, {**ok, "main": "m-fast"})
    assert cra.verify_rung_assign(inp, {**ok, "why": " "})


def test_prompt_lists_models_and_previous_rungs():
    text = cra.prompt_rung_assign({"models": cr.catalog_of(LIST), "previous": {"cheap": "a", "main": "b", "strong": "c"}}, None)
    assert "m-fast -- Fast and affordable" in text and "cheap: a, main: b, strong: c" in text
    assert "(none yet)" in cra.prompt_rung_assign({"models": []}, None)


# --- the Codex session ------------------------------------------------------------------------

class FakeCodex:
    def __init__(self):
        self.models, self.interrupts = [], 0

    async def set_model(self, model):
        self.models.append(model)

    async def interrupt(self):
        self.interrupts += 1

    async def list_models(self):
        return LIST


@pytest.fixture
def codex(monkeypatch, tmp_path):
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, provider: None)
    monkeypatch.delenv("CAROLINE_NO_LADDER", raising=False)
    monkeypatch.setattr("app.task_model.enabled", lambda tab_id: False)      # a held model: test_task_model.py

    async def assign(catalog, previous):
        return ("m-fast", "m-sol", "m-astra"), "descriptions"

    monkeypatch.setattr(cr, "_assign", assign)
    s = Session(client=FakeCodex())
    s.engine_kind, s.workspace_dir = "openai", str(tmp_path)
    return s


def test_session_tells_the_owner_the_first_rungs_once(codex, monkeypatch):
    verdicts(monkeypatch, ("done", ""))

    async def go():
        await codex._ladder_before_yield(user_item("hi"))
        await codex._ladder_on_result(result_msg("hello"))
        await codex._ladder_before_yield(user_item("again"))

    run(go())
    notes = [e for e in codex.sent if "ladder of models" in str(e)]
    assert len(notes) == 1 and codex.client.models == ["m-sol"]     # a new session: the main rung (2026-12-31)


def test_pinned_codex_model_turns_the_ladder_off(codex, monkeypatch):
    monkeypatch.setattr("app.chat_session_mixins.ladder.get_model_override", lambda ws, provider: "pinned" if provider == "openai" else None)
    codex._ladder_model = "m-fast"
    run(codex._ladder_before_yield(user_item("hi")))
    assert codex._ladder is None and codex.client.models == ["pinned"]


def test_codex_stall_interrupts_and_goes_on_one_rung_up(codex):
    async def go():
        await codex._ladder_before_yield(simple_item("fix it"))       # started at the bottom by a clearly simple advice
        turn = codex._ladder
        for i in range(5):
            codex._ladder_observe(tool_wire(f"c{i}"))
            codex._ladder_observe({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"c{i}", "content": "error: failed", "is_error": True}]}})
            await codex._ladder_stall_check()
        swallowed = await codex._ladder_on_result(result_msg(""))
        return turn, swallowed

    turn, swallowed = run(go())
    assert codex.client.interrupts == 1 and codex.client.models == ["m-fast", turn.rungs[1]]
    assert swallowed and turn.rung == 1 and turn.active and turn.restart_note == ""
    [note] = codex.queue
    assert note["ladder_continuation"] and "going round in circles" in str(note["message"])
