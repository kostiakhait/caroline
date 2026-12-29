"""app/memory_topics.py -- the topics of the prompt are chosen by a microagent from the LRU and LFU lists; no fixed number.
Run: python -m pytest test_memory_topics_pick.py -q"""
import asyncio
import json
import time
from datetime import datetime, timezone

from app import curated_block, memory_topics as mt
from app.microagents import memory_topics_pick as agent


def _iso(age_s: float) -> str:
    return datetime.fromtimestamp(time.time() - age_s, timezone.utc).isoformat().replace("+00:00", "Z")


def _fill(ws, n):
    for i in range(n):
        mt.update_topic(ws, {"id": f"t{i}", "description": f"topic number {i} " + "d" * 300, "status": "open",
                             "last_episode_at": _iso(3600 * (i + 1)), "episode_count": i % 5 + 1})


def test_no_fixed_number_and_no_cut_description(tmp_path):
    ws = str(tmp_path)
    _fill(ws, 45)
    clause = mt.memory_topics_system_prompt_clause(ws, "1")
    assert sum(1 for line in clause.splitlines() if line.startswith("- topic number")) == 45
    assert "d" * 300 in clause


def test_lru_and_lfu_lists(tmp_path):
    ws = str(tmp_path)
    _fill(ws, 6)
    lru, lfu = mt.lru_lfu(ws)
    assert lru[0] == "t5" and lru[-1] == "t0"                    # least recently worked on first
    assert lfu[:2] == ["t5", "t0"] and lfu[-1] == "t4"           # least often first (counts 1,2,3,4,5,1), the older first among equals


def test_the_chosen_topics_are_listed_and_the_rest_are_left_to_request_info(tmp_path):
    ws = str(tmp_path)
    _fill(ws, 6)
    key = mt._pick_key(ws, "1", time.time())
    curated_block.store(ws, "memory_topics", key, ["t1", "t3"])
    listed = [t["id"] for t in mt.prompt_topics(ws, "1")]
    assert listed == ["t1", "t3"]


def test_an_old_topic_the_agent_keeps_gets_its_own_group(tmp_path):
    ws = str(tmp_path)
    mt.update_topic(ws, {"id": "old", "description": "an old but important track", "status": "open",
                         "last_episode_at": _iso(40 * 86400), "episode_count": 30})
    key = mt._pick_key(ws, "1", time.time())
    curated_block.store(ws, "memory_topics", key, ["old"])
    clause = mt.memory_topics_system_prompt_clause(ws, "1")
    assert "Older, but still in use or important:\n- an old but important track" in clause


def test_what_was_worked_on_after_the_last_choice_is_listed_too(tmp_path):
    ws = str(tmp_path)
    _fill(ws, 3)
    curated_block.store(ws, "memory_topics", "an older key", ["t0"])
    path = curated_block._path(ws, "memory_topics")
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved["at"] = time.time() - 600
    path.write_text(json.dumps(saved), encoding="utf-8")
    mt.update_topic(ws, {"id": "fresh", "description": "just now", "status": "open", "last_episode_at": _iso(1), "episode_count": 1})
    assert {t["id"] for t in mt.prompt_topics(ws, "1")} == {"t0", "fresh"}


def test_background_choice_is_used_by_the_next_prompt(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _fill(ws, 5)

    async def choose(workspace_dir, tab_id, now=None):
        return ["t2"]

    monkeypatch.setattr(mt, "choose_topics", choose)

    async def run():
        mt.prompt_topics(ws, "1")
        await asyncio.sleep(0.05)
        return [t["id"] for t in mt.prompt_topics(ws, "1")]

    assert asyncio.run(run()) == ["t2"]


def test_agent_verify():
    inp = {"topics": [{"id": "a"}, {"id": "b"}], "current_id": "a"}
    assert agent.verify_topics_pick(inp, {"ids": ["b"]})               # the current track must be listed
    assert agent.verify_topics_pick(inp, {"ids": ["a", "zzz"]})        # an unknown id
    assert agent.verify_topics_pick(inp, {"ids": ["a", "a"]})
    assert agent.verify_topics_pick(inp, {"ids": ["a"]}) is None
