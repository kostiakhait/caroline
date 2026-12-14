"""The Ferret programmer is isolated from the secretary (owner, 2026-12-14): no tools for mail, calendar, documents or messengers, no
secretary instructions, and what an earlier start brought from Notes is moved out of her workspace."""
import pytest

from app import constructor_isolation, policies, product_role, settings_mirror, tab_profile
from app.plugins import loader

SECRETARY = {"email", "email-batch", "messenger", "telegram", "calendar", "owner_calendar", "scheduler", "document_write",
             "companion", "ratatosk"}
SHARED = {"notes", "memory", "memory-search"}     # held by the server, for both


@pytest.fixture
def programmer(monkeypatch):
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", "1")


def test_she_has_none_of_the_secretarys_tools(programmer):
    names = {p.name for p in loader.discover_plugins()}
    assert not (SECRETARY & names) and SHARED | {"shell", "files", "ferret-editor"} <= names


def test_the_secretary_keeps_them(monkeypatch):
    monkeypatch.delenv("CAROLINE_FERRET_EDITOR", raising=False)
    assert SECRETARY - {"document_write"} <= {p.name for p in loader.discover_plugins()}
    assert policies.memory_check_first_instruction()


def test_no_secretary_instructions_and_no_settings_but_the_account(programmer, tmp_path):
    assert not product_role.secretary_duties_apply()
    assert policies.memory_check_first_instruction() and policies.sending_account_instruction() == ""
    assert {i.name for i in settings_mirror._items(str(tmp_path))} == {"subscription", "wizard"}


def test_what_came_from_notes_is_moved_out(programmer, tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    for name in ("schedule.json", "subscription.json", "owner_profile.json"):
        (ws / name).write_text("[]", encoding="utf-8")
    aside = constructor_isolation.isolate(str(ws))
    assert aside and (tab_profile.Path(aside) / "schedule.json").exists()
    assert sorted(p.name for p in ws.iterdir()) == [constructor_isolation.MARKER, "subscription.json"]
    assert constructor_isolation.isolate(str(ws)) is None


def test_the_secretarys_workspace_is_never_touched(monkeypatch, tmp_path):
    monkeypatch.delenv("CAROLINE_FERRET_EDITOR", raising=False)
    (tmp_path / "schedule.json").write_text("[]", encoding="utf-8")
    assert constructor_isolation.isolate(str(tmp_path)) is None and (tmp_path / "schedule.json").exists()
