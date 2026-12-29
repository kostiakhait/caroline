"""app/working_memory.py -- nothing is evicted, the prompt block is assembled by a microagent. Run: python -m pytest test_working_memory_block.py -q"""
import asyncio

from app import curated_block, working_memory as wm
from app.microagents import memory_working_block as agent


def test_nothing_is_ever_pushed_out(tmp_path):
    ws = str(tmp_path)
    for i in range(40):
        wm.remember_fact(ws, "facts", f"key{i}", "value " + "x" * 200)
    assert len(wm.list_facts(ws, "facts")) == 40


def test_fallback_block_holds_whole_facts_within_the_budget_and_keeps_the_store(tmp_path):
    ws = str(tmp_path)
    for i in range(40):
        wm.remember_fact(ws, "facts", f"key{i}", "value " + "x" * 200)
    block = wm.working_memory_system_prompt_clause(wm.load_working_memory(ws))
    assert 0 < len(block) <= wm.BLOCK_CHARS
    assert all(line.endswith("x" * 200) for line in block.splitlines()[1:])     # no fact is cut
    assert len(wm.list_facts(ws)) == 40


def test_empty_store_is_no_block(tmp_path):
    assert wm.working_memory_system_prompt_clause(wm.load_working_memory(str(tmp_path)), str(tmp_path)) == ""


def test_the_block_chosen_for_this_store_is_used_and_a_changed_store_starts_a_new_choice(tmp_path):
    ws = str(tmp_path)
    wm.remember_fact(ws, "contacts", "Anna", "anna@example.com")
    store = wm.load_working_memory(ws)
    key = curated_block.fingerprint(wm._facts_for_agent(store))
    curated_block.store(ws, "working_memory", key, "CHOSEN BLOCK")
    assert wm.working_memory_system_prompt_clause(store, ws) == "CHOSEN BLOCK"
    wm.remember_fact(ws, "contacts", "Boris", "boris@example.com")
    changed = wm.working_memory_system_prompt_clause(wm.load_working_memory(ws), ws)
    assert changed == "CHOSEN BLOCK"                                              # the last choice until a new one is made


def test_background_choice_is_stored_for_the_next_prompt(tmp_path, monkeypatch):
    ws = str(tmp_path)
    wm.remember_fact(ws, "contacts", "Anna", "anna@example.com")

    async def choose(store, request=""):
        return "AGENT BLOCK"

    monkeypatch.setattr(wm, "choose_block", choose)

    async def run():
        wm.working_memory_system_prompt_clause(wm.load_working_memory(ws), ws)
        await asyncio.sleep(0.05)
        return wm.working_memory_system_prompt_clause(wm.load_working_memory(ws), ws)

    assert asyncio.run(run()) == "AGENT BLOCK"


def test_agent_rejects_a_block_over_budget_or_with_a_changed_value():
    facts = [{"category": "contacts", "key": "Anna", "value": "anna@example.com", "uses": 1, "last_used": "2026-12-29"}]
    inp = {"facts": facts, "budget": 100}
    assert agent.verify_working_block(inp, {"text": "x" * 101})
    assert agent.verify_working_block(inp, {"text": "Things...\n[contacts] Anna: anna@exampl"})
    assert agent.verify_working_block(inp, {"text": "Things...\n[contacts] Anna: anna@example.com"}) is None
