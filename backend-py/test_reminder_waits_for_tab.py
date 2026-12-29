"""A follow-up of hers waits while its tab is working on a turn, then does only what is left (2026-12-25: two of her
worked on the same Play Console upload at once). No model, no network.
Run: python -m pytest test_reminder_waits_for_tab.py -q"""

from types import SimpleNamespace

import app.main as m


class _Pseudo:
    tab_id = "2-bg-r1"

    def __init__(self):
        self.injected = []

    def inject_proactive(self, text, **_kw):
        self.injected.append(text)
        return True


def _setup(monkeypatch, tab_busy):
    pseudo = _Pseudo()
    owner = SimpleNamespace(turn_pending=tab_busy, has_live_dialog=lambda: False)
    monkeypatch.setattr(m, "sessions", {"2": owner})
    monkeypatch.setattr(m, "_DEFERRED_WHILE_TAB_WORKED", set())
    monkeypatch.setattr(m.pseudo_tab, "is_waiting_on_retry", lambda *a: False)
    monkeypatch.setattr(m.pseudo_tab, "get_or_create_pseudo_session_sync", lambda *a, **k: pseudo)
    monkeypatch.setattr(m.pseudo_tab, "set_pseudo_turn_task", lambda *a: None)
    monkeypatch.setattr(m.pseudo_tab, "set_pseudo_turn_always_relay", lambda *a: None)
    monkeypatch.setattr(m.pseudo_tab, "set_pseudo_turn_reminder", lambda *a: None)
    monkeypatch.setattr(m.memory_turns, "start_service_turn", lambda *a: None)
    monkeypatch.setattr(m, "_owner_dialogue_for_reminder", lambda *a: "")
    monkeypatch.setattr(m, "_rules_first", lambda: "")
    monkeypatch.setattr("app.plugins.scheduler_plugin.mark_reminder_running", lambda *a: None)
    return owner, pseudo


REMINDER = {"id": "r1", "tabId": "2", "note": "Загрузить AAB", "dueAtIso": "2026-12-25T02:00:00+01:00", "eventType": "user"}


def test_a_follow_up_waits_for_the_working_tab_then_does_only_what_is_left(monkeypatch):
    owner, pseudo = _setup(monkeypatch, tab_busy=True)
    assert m._on_reminder_due(dict(REMINDER)) is False and pseudo.injected == []
    assert m._on_reminder_due(dict(REMINDER)) is False   # still working: asked again on the next tick
    owner.turn_pending = False
    assert m._on_reminder_due(dict(REMINDER)) is True
    assert "do only what is still left" in pseudo.injected[0]
    assert m._DEFERRED_WHILE_TAB_WORKED == set()


def test_a_follow_up_of_an_idle_tab_fires_at_once_without_the_note(monkeypatch):
    _, pseudo = _setup(monkeypatch, tab_busy=False)
    assert m._on_reminder_due(dict(REMINDER)) is True
    assert "do only what is still left" not in pseudo.injected[0]


def test_a_recurring_routine_is_not_held(monkeypatch):
    _, pseudo = _setup(monkeypatch, tab_busy=True)
    monkeypatch.setattr("app.message_reports.report_block", lambda *a: "")
    assert m._on_reminder_due({**REMINDER, "cron": "0 0 * * * *"}) is True and len(pseudo.injected) == 1
