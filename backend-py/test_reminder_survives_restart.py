"""A reminder whose turn is cut off by a restart is run once more by the next process (2026-12-02)."""

from datetime import datetime, timedelta

from app.plugins import scheduler_plugin as sp


def test_a_running_reminder_is_resumed_by_the_next_process_only(tmp_path, monkeypatch):
    path = tmp_path / "schedule.json"
    monkeypatch.setattr(sp, "_schedule_path", lambda: path)
    monkeypatch.setattr(sp, "_resumed_this_process", set())
    later = (datetime.now().astimezone() + timedelta(hours=2)).isoformat()
    sp._save_reminders([{"id": "r1", "note": "mail report", "dueAtIso": later, "cron": "0 0 */2 * * *"}])

    sp.mark_reminder_running("r1")
    assert sp._load_reminders()[0].get("awaitingRetry")
    # this process does not start it again while its turn runs
    resume = bool(sp._load_reminders()[0].get("awaitingRetry")) and "r1" not in sp._resumed_this_process
    assert not resume
    # the next process (a fresh set) does
    monkeypatch.setattr(sp, "_resumed_this_process", set())
    resume = bool(sp._load_reminders()[0].get("awaitingRetry")) and "r1" not in sp._resumed_this_process
    assert resume
    # a reply that got through clears it
    sp.set_reminder_awaiting_retry("r1", False)
    assert not sp._load_reminders()[0].get("awaitingRetry")


def test_a_reminder_cut_off_on_purpose_is_not_run_again(tmp_path, monkeypatch):
    from app import pseudo_tab

    path = tmp_path / "schedule.json"
    monkeypatch.setattr(sp, "_schedule_path", lambda: path)
    monkeypatch.setattr(sp, "_resumed_this_process", set())
    sp._save_reminders([{"id": "r2", "note": "x", "dueAtIso": datetime.now().astimezone().isoformat()}])
    sp.mark_reminder_running("r2")
    pseudo_id = pseudo_tab.pseudo_tab_id("1", "r2")
    monkeypatch.setattr(pseudo_tab, "_pseudo_ids_of", lambda activity: [pseudo_id])
    pseudo_tab.kill_activity("r2")
    assert not sp._load_reminders()[0].get("awaitingRetry")
