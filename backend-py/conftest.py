"""Shared test setup.

app/sw_reach.py keeps whether squirrelwisdom.com answered last in module state. A test that happens to reach the real server
and fail (a network without it) would leave it set, and every later test that submits a turn would find the turn queued. Each
test starts with the server taken as reachable; a test about reachability sets it itself."""

import os
import tempfile

import pytest


def pytest_configure(config):
    """No test ever writes into the workspace of the Caroline installed on this machine: before any module of hers is
    imported, the workspace is a folder of the run's own (beside --basetemp, when one is given). 2027-01-01: a made-up letter
    of a test stood in the owner's own record of what was sent."""
    base = config.option.basetemp
    folder = f"{base}-workspace" if base else tempfile.mkdtemp(prefix="caroline-test-workspace-")
    os.makedirs(folder, exist_ok=True)
    os.environ["CAROLINE_WORKSPACE_DIR"] = str(folder)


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
def _reminders_are_hers_unless_said(monkeypatch):
    """scheduler_plugin asks reminder.whose (a model) whose a reminder is. A test never asks a model: a reminder is hers
    unless the test says otherwise."""
    from app.plugins import scheduler_plugin

    async def hers(note, schedule):
        return {"whose": "caroline", "title": "", "why": "test"}

    monkeypatch.setattr(scheduler_plugin, "_whose", hers)


@pytest.fixture(autouse=True)
def _never_the_owners_account(monkeypatch, tmp_path_factory):
    """No test ever signs in to the owner's SquirrelWisdom account (owner, 2026-12-27: «навсегда прекратить тестировать
    на моем аккаунте»). The login file every server call starts from (~/.mcp-notes/credentials.json) is an empty folder of
    the test's own, and no session minted before is reused: a test that reaches for the server finds nobody signed in.
    A test that needs a login gives one of its own (a test account), never this machine's."""
    from app import login_api
    from app.plugins import companion_api, sw_api

    monkeypatch.setattr(sw_api, "CREDENTIALS_PATH", tmp_path_factory.mktemp("no-login") / "credentials.json")
    monkeypatch.setattr(login_api, "_cached_v2_session", None)
    monkeypatch.setattr(companion_api, "_cached_session", None)


@pytest.fixture(autouse=True)
def _no_state_sync_to_the_real_server(monkeypatch):
    """A test never syncs her state with the account's server (app/state_sync.py): a loop that ticks finds nobody signed
    in. test_state_sync.py calls sync_store itself, over a server of its own."""
    from app import state_sync

    monkeypatch.setattr(state_sync, "_signed_in", lambda: False)


@pytest.fixture(autouse=True)
def _matters_and_wording_unless_said(monkeypatch):
    """matter.check and memory.formulate are models too. In a test a matter has grounds, its time is her own wake-up,
    and a rule or a note is kept as written, unless the test says otherwise."""
    from app import instruction_capture, matters
    from app.plugins import scheduler_plugin

    async def grounded(workspace_dir, note, when, source, tab_id, written_at=None):
        return {"grounds": True, "date_kind": "wakeup", "date_by_owner": False, "dismissed": False, "why": "test"}

    async def as_written_note(note):
        return note, ""

    async def as_written_rule(text, context, stored):
        return {"text": text}

    monkeypatch.setattr(matters, "check", grounded)
    monkeypatch.setattr(scheduler_plugin, "_formulate_note", as_written_note)
    monkeypatch.setattr(instruction_capture, "formulate", as_written_rule)


@pytest.fixture(autouse=True)
def _mail_cache_of_the_test(monkeypatch, tmp_path_factory):
    """The mail page's copy of letters (app/mail_cache.py) is kept in a folder of the test's own, never in this machine's
    workspace: a test's letters never show on the owner's page."""
    from app import mail_cache

    monkeypatch.setattr(mail_cache, "WORKSPACE_DIR", str(tmp_path_factory.mktemp("mail-cache")))
