"""A short failure of the subscription check never sends a session to a bad pasted key, and a key the provider
rejected is not used again by itself (2026-12-30, live: 443 refusals of one invalid key in a day)."""
import asyncio
import json

from app import subscription_mode as sm


def _workspace(tmp_path, monkeypatch, *, key=None, stored_login=False):
    monkeypatch.setenv("CAROLINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    (tmp_path / "claude-config").mkdir()
    if key:
        (tmp_path / "subscription.json").write_text(json.dumps({"ownAnthropicApiKey": key}), encoding="utf-8")
    if stored_login:
        (tmp_path / "claude-config" / ".credentials.json").write_text(
            json.dumps({"claudeAiOauth": {"accessToken": "a", "refreshToken": "r", "expiresAt": 1}}), encoding="utf-8")
    return str(tmp_path)


def _auth_status(monkeypatch, result):
    async def fake(*, serve_stale=True):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(sm, "get_claude_auth_status", fake)
    monkeypatch.setattr(sm, "load_credentials", lambda: None)


def test_failed_auth_status_keeps_the_stored_subscription(tmp_path, monkeypatch):
    ws = _workspace(tmp_path, monkeypatch, key="sk-ant-bad", stored_login=True)
    _auth_status(monkeypatch, {"code": 1, "stdout": "", "stderr": "token expired"})
    assert asyncio.run(sm.resolve_mode(ws, "1")).chat_source == "own-anthropic-oauth"
    _auth_status(monkeypatch, {"code": 0, "stdout": json.dumps({"loggedIn": False})})
    assert asyncio.run(sm.resolve_mode(ws, "1")).chat_source == "own-anthropic-oauth"
    _auth_status(monkeypatch, RuntimeError("wedged"))
    assert asyncio.run(sm.resolve_mode(ws, "1")).chat_source == "own-anthropic-oauth"


def test_without_a_stored_login_the_key_is_used(tmp_path, monkeypatch):
    ws = _workspace(tmp_path, monkeypatch, key="sk-ant-good")
    _auth_status(monkeypatch, {"code": 1, "stdout": ""})
    assert asyncio.run(sm.resolve_mode(ws, "1")).chat_source == "own-anthropic-key"
    assert asyncio.run(sm.build_options_env(ws, sm.ResolvedMode("own-anthropic-key", False)))["ANTHROPIC_API_KEY"] == "sk-ant-good"


def test_a_rejected_key_is_not_used_again_until_saved_anew(tmp_path, monkeypatch):
    ws = _workspace(tmp_path, monkeypatch, key="sk-ant-bad")
    _auth_status(monkeypatch, {"code": 1, "stdout": ""})
    sm.mark_own_anthropic_api_key_rejected(ws, "sk-ant-bad")
    assert sm.usable_own_anthropic_api_key(ws) is None
    assert sm.get_own_anthropic_api_key(ws) == "sk-ant-bad", "Settings still show the key"
    assert asyncio.run(sm.resolve_mode(ws, "1")).chat_source == "none"
    assert asyncio.run(sm.build_options_env(ws, sm.ResolvedMode("own-anthropic-key", False))) is None
    sm.set_own_anthropic_api_key(ws, "sk-ant-bad")
    assert sm.usable_own_anthropic_api_key(ws) == "sk-ant-bad", "saved on purpose: tried again"


def test_marking_another_key_changes_nothing(tmp_path, monkeypatch):
    ws = _workspace(tmp_path, monkeypatch, key="sk-ant-new")
    sm.mark_own_anthropic_api_key_rejected(ws, "sk-ant-old")
    assert sm.usable_own_anthropic_api_key(ws) == "sk-ant-new"
