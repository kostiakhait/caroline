"""app/owner_settings.py: the timings the owner changes in the dialogue."""

import asyncio
import json

import pytest

from app import notification_policy, owner_settings as os_
from app.plugins import owner_settings_plugin as plugin


def test_a_value_is_stored_checked_and_reset(tmp_path):
    ws = str(tmp_path)
    for row in os_.describe(ws):
        assert row["value"] == row["default"]                       # nothing set: every default readable
    assert os_.set_value(ws, "calendar.reminder_minutes_before", "15, 120") == [120, 15]
    assert os_.get(ws, "calendar.reminder_minutes_before") == [120, 15]
    assert os_.reset(ws, "calendar.reminder_minutes_before") == [60, 15]
    assert os_.set_value(ws, "mail.reply_watch", "2x10, 30x4") == [[2, 10], [30, 4]]
    for key, bad in (("calendar.digest_time", "25:00"), ("mail.check_every_minutes", "0"), ("mail.reply_watch", "x")):
        with pytest.raises(ValueError):
            os_.set_value(ws, key, bad)


def test_the_notification_timings_keep_their_own_store(tmp_path):
    ws = str(tmp_path)
    os_.set_value(ws, "notifications.digest_minutes", "45")
    assert notification_policy.load(ws)["digest_minutes"] == 45 and os_.get(ws, "notifications.digest_minutes") == 45
    assert os_.reset(ws, "notifications.digest_minutes") == 30 and notification_policy.load(ws)["digest_minutes"] == 30


def test_the_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "WORKSPACE_DIR", str(tmp_path))
    assert "is now 10" in asyncio.run(plugin.settings_set({"key": "mail.check_every_minutes", "value": "10"}, None))["text"]
    rows = {r["key"]: r for r in json.loads(asyncio.run(plugin.settings_list({}, None))["text"])}
    assert rows["mail.check_every_minutes"]["value"] == 10 and rows["mail.check_every_minutes"]["default"] == 5
    assert asyncio.run(plugin.settings_set({"key": "nope", "value": "1"}, None))["is_error"]
    assert asyncio.run(plugin.settings_set({"key": "calendar.digest_time", "value": "late"}, None))["is_error"]
    assert "default: 5" in asyncio.run(plugin.settings_reset({"key": "mail.check_every_minutes"}, None))["text"]


def test_a_shortened_reply_schedule_does_not_break_a_running_watch(tmp_path):
    from app.chat_session_mixins.reply_watch import ReplyWatchMixin

    session = ReplyWatchMixin()
    session.workspace_dir, session.tab_id, session.ended, session.headless = str(tmp_path), "1", False, False
    delays = []
    session._schedule_reply_watch_tick = lambda key, delay: delays.append(delay)

    async def creds(address, args=None):
        return {}

    async def latest(creds, person):
        return 5

    session._reply_watch_credentials, session._reply_watch_latest_uid = creds, latest
    session._reply_watches()["k"] = {"address": "a@b", "from": "c@d", "baseline_uid": 5, "phase": 1, "tick": 0}
    os_.set_value(str(tmp_path), "mail.reply_watch", "7x3")
    asyncio.run(session._reply_watch_tick("k"))
    assert delays == [420.0]


def test_calendar_leads_come_from_the_setting(tmp_path):
    from app import calendar_watch as cw

    os_.set_value(str(tmp_path), "calendar.reminder_minutes_before", "30")
    assert [lead.total_seconds() for lead in cw._leads(str(tmp_path))] == [1800]


def test_slack_lists_are_read_to_the_last_page():
    from app.slack_channel import _all_pages

    async def call(limit, cursor="", **kwargs):
        return {"messages": [2], "response_metadata": {}} if cursor else {"messages": [1], "response_metadata": {"next_cursor": "n"}}

    assert asyncio.run(_all_pages(call, "messages")) == [1, 2]
