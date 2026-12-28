"""Shared test setup.

app/sw_reach.py keeps whether squirrelwisdom.com answered last in module state. A test that happens to reach the real server
and fail (a network without it) would leave it set, and every later test that submits a turn would find the turn queued. Each
test starts with the server taken as reachable; a test about reachability sets it itself."""

import pytest


@pytest.fixture(autouse=True)
def _server_reachable_at_start():
    from app import sw_reach

    sw_reach.answered()
    yield


@pytest.fixture(autouse=True)
def _tools_change_nothing_unless_said(monkeypatch):
    """operations.dispatch asks sw.tool.effect (a model, over the network) whether a tool changes something
    (app/action_outcome.py). A test never asks a model: its tools change nothing unless the test says otherwise."""
    from app import operations

    monkeypatch.setattr(operations, "_tool_changes", lambda plugin_tool, tab_id: False)


@pytest.fixture(autouse=True)
def _never_the_owners_account(monkeypatch, tmp_path_factory):
    """No test ever signs in to the owner's SquirrelWisdom account (owner, 2026-12-27: «навсегда прекратить тестировать
    на моем аккаунте»). The login file every server call starts from (~/.mcp-notes/credentials.json) is an empty folder of
    the test's own, and no session minted before is reused: a test that reaches for the server finds nobody signed in.
    A test that needs a login gives one of its own (a test account), never this machine's."""
    from app import login_api
    from app.plugins import sw_api

    monkeypatch.setattr(sw_api, "CREDENTIALS_PATH", tmp_path_factory.mktemp("no-login") / "credentials.json")
    monkeypatch.setattr(login_api, "_cached_v2_session", None)
