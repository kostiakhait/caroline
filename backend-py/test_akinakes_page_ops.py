"""The Akinakes Agents page talks to the backend through /api/control (app/main.py, ops akinakes_*): the cards, one card
opened, and the owner's controls. There is no op that instructs an agent."""

from __future__ import annotations

import asyncio
import json

import pytest

from app import agent_bus, akinakes_agents as aa, main, workspace_dir as ws


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    agent_bus._conn = None
    yield tmp_path
    if agent_bus._conn is not None:
        agent_bus._conn.close()
        agent_bus._conn = None


def _op(op, **kw):
    res = asyncio.run(main.handle_control_request({"op": op, **kw}))
    assert res["ok"], res
    return json.loads(res["stdout"])


def test_the_page_creates_changes_suspends_and_deletes_an_agent(env):
    rec = _op("akinakes_create", name="Play publisher", purpose="Publish Wildcat", mode="sw", idleS=120, domains="google-play, Play")
    assert rec["mode"] == "sw" and rec["idleS"] == 120 and rec["domains"] == ["google-play", "play"]
    rows = _op("akinakes_list")["rows"]
    assert [r["name"] for r in rows] == ["Play publisher"] and rows[0]["state"] in ("waiting", "working")
    changed = _op("akinakes_update", id=rec["id"], purpose="Publish Wildcat and ShortNerdCat", idleS=1800)
    assert changed["purpose"].endswith("ShortNerdCat") and changed["idleS"] == 1800
    _op("akinakes_suspend", id=rec["id"])
    assert _op("akinakes_list")["rows"][0]["state"] == "suspended"
    _op("akinakes_resume", id=rec["id"])
    detail = _op("akinakes_detail", id=rec["id"])
    assert detail["agent"]["state"] == "active" and "monologue" in detail and "bus" in detail
    assert _op("akinakes_delete", id=rec["id"]) is True
    assert _op("akinakes_list")["rows"] == []
    assert not (env / "akinakes_agents" / rec["id"]).exists()


def test_stop_all_and_resume_all_from_the_page():
    _op("akinakes_stop_all")
    assert _op("akinakes_list")["stopped"] is True
    _op("akinakes_resume_all")
    assert _op("akinakes_list")["stopped"] is False


def test_the_page_cannot_instruct_an_agent_or_reach_an_unknown_one():
    rec = aa.create("A", "B")
    res = asyncio.run(main.handle_control_request({"op": "akinakes_instruct", "id": rec["id"], "text": "do it"}))
    assert not res["ok"]
    res = asyncio.run(main.handle_control_request({"op": "akinakes_detail", "id": "ak-nope"}))
    assert not res["ok"]
    asyncio.run(main.handle_control_request({"op": "akinakes_update", "id": rec["id"], "corrections": [{"text": "do it"}]}))
    assert aa.load(rec["id"])["corrections"] == []          # what is not a setting is dropped
