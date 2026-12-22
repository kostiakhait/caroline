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
