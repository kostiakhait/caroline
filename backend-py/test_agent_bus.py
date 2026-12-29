"""The agent bus inside Caroline (app/agent_bus.py; PLAN-AKINAKES-AGENTS section 2)."""

from __future__ import annotations

import pytest

from app import agent_bus, workspace_dir as ws


@pytest.fixture(autouse=True)
def bus(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    agent_bus._conn = None
    yield
    if agent_bus._conn is not None:
        agent_bus._conn.close()
        agent_bus._conn = None


def test_an_addressed_message_is_handed_over_once():
    agent_bus.register("agent:a")
    agent_bus.register("tab:1")
    sent = agent_bus.publish("tab:1", "hello", to="agent:a")
    assert agent_bus.pending("agent:a") == 1
    got = agent_bus.poll("agent:a")
    assert [m["text"] for m in got] == ["hello"] and got[0]["from"] == "tab:1" and got[0]["chain"] == sent["chain"]
    assert agent_bus.poll("agent:a") == [] and agent_bus.pending("agent:a") == 0


def test_a_reply_keeps_the_chain():
    agent_bus.register("agent:a")
    agent_bus.register("tab:1")
    first = agent_bus.publish("tab:1", "question", to="agent:a")
    agent_bus.publish("agent:a", "answer", to="tab:1", chain=first["chain"])
    assert [m["text"] for m in agent_bus.chain_messages(first["chain"])] == ["question", "answer"]


def test_a_field_of_work_goes_to_the_agent_that_declared_it_with_the_fewest_waiting():
    agent_bus.register("agent:a", ["ferret"])
    agent_bus.register("agent:b", ["ferret", "play"])
    agent_bus.register("tab:1")
    agent_bus.publish("tab:1", "m1", to="agent:a")
    sent = agent_bus.publish("tab:1", "model please", domain="Ferret")
    assert sent["recipient"] == "agent:b"
    assert agent_bus.publish("tab:1", "publish it", domain="play")["recipient"] == "agent:b"


def test_a_message_for_a_field_nobody_has_waits_for_the_first_who_declares_it():
    agent_bus.register("tab:1")
    sent = agent_bus.publish("tab:1", "anyone for facebook?", domain="facebook")
    assert sent["recipient"] is None
    agent_bus.register("agent:fb", ["facebook"])
    assert [m["text"] for m in agent_bus.poll("agent:fb")] == ["anyone for facebook?"]


def test_the_sender_never_gets_its_own_field_message_and_unknown_addressees_are_refused():
    agent_bus.register("agent:a", ["x"])
    assert agent_bus.publish("agent:a", "mine", domain="x")["recipient"] is None
    with pytest.raises(ValueError):
        agent_bus.publish("agent:a", "hi", to="agent:nobody")
    with pytest.raises(ValueError):
        agent_bus.publish("agent:a", "hi")


def test_a_participant_that_leaves_keeps_no_trace():
    agent_bus.register("agent:a")
    agent_bus.register("tab:1")
    agent_bus.publish("tab:1", "x", to="agent:a")
    agent_bus.publish("agent:a", "y", to="tab:1")
    agent_bus.unregister("agent:a")
    assert agent_bus.history("agent:a") == [] and "agent:a" not in agent_bus.members()
    assert agent_bus.poll("tab:1") == []
