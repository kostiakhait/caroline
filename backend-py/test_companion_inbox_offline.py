"""The phone inbox loop while the server cannot be reached (2026-11-22): one failed read per tick, not one per tab
plus one per sync. Run: python -m pytest test_companion_inbox_offline.py -q"""

import asyncio

import httpx
import pytest

from app import remote_tabs
from app.plugins import companion_api as ca
from app.plugins.sw_api import SwApiError


def _inbox(tab_id):
    return remote_tabs.tab_key("m1", tab_id, "inbox")


@pytest.fixture
def tick(monkeypatch):
    reads, syncs = [], []
    monkeypatch.setattr(ca, "is_logged_in", lambda: True)
    monkeypatch.setattr(ca, "current_tab_list", lambda workspace_dir: [])
    monkeypatch.setattr("app.machine.machine_id", lambda workspace_dir: "m1")

    async def sync(*args, **kwargs):
        syncs.append(args)

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(ca, "_remove_legacy_keys", nothing)
    for name in ("_sync_machine_info", "_sync_history"):
        monkeypatch.setattr(ca, name, sync)

    def run(error):
        async def read(path):
            reads.append(path)
            if error is not None:
                raise error
            return {}

        monkeypatch.setattr(ca, "get_all_mine", read)
        asyncio.run(ca._inbox_loop_tick(".", lambda: ["1", "2", "3"], lambda *a: True, lambda: {}, lambda: {}, lambda tab: None))
        return reads, syncs

    return run


def test_offline_one_read_and_no_syncs(tick):
    reads, syncs = tick(httpx.ConnectError("[Errno 11001] getaddrinfo failed"))
    assert reads == [_inbox("1")] and syncs == []


def test_an_http_error_still_reads_every_tab_and_syncs(tick):
    reads, syncs = tick(SwApiError('SquirrelWisdom API HTTP 504 for command "var:getAllMine"'))
    assert reads == [_inbox("1"), _inbox("2"), _inbox("3")] and len(syncs) == 2


def test_a_server_that_cannot_be_connected_to_in_time_is_unreachable_too(tick):
    reads, syncs = tick(httpx.ConnectTimeout("timed out"))
    assert reads == [_inbox("1")] and syncs == []


def test_a_read_that_times_out_once_connected_still_reads_the_other_tabs_and_syncs(tick):
    reads, syncs = tick(httpx.ReadTimeout("The read operation timed out"))
    assert reads == [_inbox("1"), _inbox("2"), _inbox("3")] and len(syncs) == 2


def test_online_nothing_changes(tick):
    reads, syncs = tick(None)
    assert len(reads) == 3 and len(syncs) == 2
