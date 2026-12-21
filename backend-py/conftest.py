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
