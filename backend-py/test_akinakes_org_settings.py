"""akinakes organization settings in the agent: its engine and its Claude subscription sign-in (2026-12-03)."""
import asyncio

import pytest

import app.akinakes_channel as ch
import app.akinakes_org_settings as org


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(org, "_org_engine", "")
    monkeypatch.delenv(org.CLAUDE_TOKEN_ENV, raising=False)
    monkeypatch.delenv("AKINAKES_CHAT_MODE", raising=False)
    monkeypatch.setattr("app.subscription_mode.get_own_anthropic_api_key", lambda ws: None)
    monkeypatch.setattr("app.subscription_mode.invalidate_claude_auth_status", lambda: None)
    return tmp_path


def apply(monkeypatch, workspace, settings):
    async def fetch():
        return settings
    monkeypatch.setattr(org, "fetch_org_settings", fetch)
    monkeypatch.setattr("app.plugins.sw_api.load_credentials", lambda: None)
    monkeypatch.setattr("app.owner_profile.get_owner_profile", lambda ws: type("P", (), {"name": "Acme"})())
    run(org.apply_org_settings(str(workspace)))


def test_the_sign_in_and_the_engine_reach_the_agent(clean, monkeypatch):
    apply(monkeypatch, clean, {"org_name": "Acme", "agent_engine": "claude", "claude_oauth_token": "sk-ant-oat01-tok"})
    import os
    assert os.environ[org.CLAUDE_TOKEN_ENV] == "sk-ant-oat01-tok"
    assert org.org_engine() == "claude" and ch.chat_mode() == "claude"


def test_signing_out_removes_the_token(clean, monkeypatch):
    import os
    monkeypatch.setenv(org.CLAUDE_TOKEN_ENV, "sk-ant-oat01-old")
    apply(monkeypatch, clean, {"org_name": "Acme", "agent_engine": "claude", "claude_oauth_token": ""})
    assert org.CLAUDE_TOKEN_ENV not in os.environ


def test_an_unknown_engine_is_ignored(clean, monkeypatch):
    apply(monkeypatch, clean, {"org_name": "Acme", "agent_engine": "sw"})
    assert org.org_engine() == "" and ch.chat_mode() == "claude"


def test_claude_without_a_sign_in_cannot_work(clean, monkeypatch):
    reason = org.engine_unready_reason(str(clean), "claude")
    assert reason and "not signed in to Claude" in reason and "Settings" in reason
    monkeypatch.setenv(org.CLAUDE_TOKEN_ENV, "sk-ant-oat01-tok")
    assert org.engine_unready_reason(str(clean), "claude") is None


def test_an_anthropic_key_is_enough_for_claude(clean, monkeypatch):
    monkeypatch.setattr("app.subscription_mode.get_own_anthropic_api_key", lambda ws: "sk-ant-api")
    assert org.engine_unready_reason(str(clean), "claude") is None


def test_a_task_is_answered_as_blocked_when_the_engine_cannot_run(clean, monkeypatch):
    told = []

    async def blocked(chain_id, reason):
        told.append((chain_id, reason))
        return {"messageId": "m"}
    monkeypatch.setattr(ch, "publish_blocked", blocked)
    assert run(ch.refuse_if_engine_unready("c1")) is True
    assert told and told[0][0] == "c1" and "not signed in to Claude" in told[0][1]
    monkeypatch.setenv(org.CLAUDE_TOKEN_ENV, "sk-ant-oat01-tok")
    told.clear()
    assert run(ch.refuse_if_engine_unready("c2")) is False and told == []
