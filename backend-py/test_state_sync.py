"""Her state in step across the account's machines (app/state_sync.py): two machines, one server, record by record."""

import asyncio
import json
from pathlib import Path

import pytest

from app import instruction_memory, machine, matters, reminder_tombstones, state_sync, user_calendar


@pytest.fixture
def server(monkeypatch):
    store: dict = {}

    async def get_mine(path):
        return json.loads(json.dumps(store[path])) if path in store else None

    async def set_mine(path, value):
        store[path] = json.loads(json.dumps(value))

    from app.plugins import companion_api

    monkeypatch.setattr(companion_api, "get_mine", get_mine)
    monkeypatch.setattr(companion_api, "set_mine", set_mine)
    return store


@pytest.fixture
def two(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    return str(a), str(b)


def sync(ws, name):
    assert asyncio.run(state_sync.sync_store(ws, name))


def schedule(ws):
    return json.loads((Path(ws) / "schedule.json").read_text(encoding="utf-8"))


def write_schedule(ws, records):
    (Path(ws) / "schedule.json").write_text(json.dumps(records), encoding="utf-8")


def test_a_rule_given_on_one_machine_is_known_on_the_other_and_a_forgotten_one_goes_on_both(server, two):
    a, b = two
    rule, _evicted, _repeated = instruction_memory.add_instruction(a, "Не докладывай письма от Upwork.")
    sync(a, "rules")
    sync(b, "rules")
    assert [i.text for i in instruction_memory.load_instructions(b)] == ["Не докладывай письма от Upwork."]
    assert instruction_memory.forget_instruction(a, rule.id)
    sync(a, "rules")
    sync(b, "rules")
    assert instruction_memory.load_instructions(b) == []


def test_a_save_of_a_list_read_before_the_sync_deletes_nothing_and_brings_back_no_old_version(server, two):
    a, b = two
    write_schedule(a, [{"id": "r1", "note": "first", "dueAtIso": "2027-01-01T09:00:00+00:00"}])
    sync(a, "schedule")
    write_schedule(b, [])
    stale = schedule(b)                                   # a writer on b read the schedule before the sync ...
    sync(b, "schedule")
    assert [r["id"] for r in schedule(b)] == ["r1"]
    write_schedule(b, stale)                              # ... and saves what it read
    sync(b, "schedule")
    assert [r["id"] for r in schedule(b)] == ["r1"]        # not deleted: only a tombstone deletes
    # a newer version made on a, and an old one written back on b, which saw the newer one
    write_schedule(a, [{**schedule(a)[0], "note": "second"}])
    sync(a, "schedule")
    sync(b, "schedule")
    old = [{**schedule(b)[0], "note": "first"}]
    write_schedule(b, old)
    sync(b, "schedule")
    assert schedule(b)[0]["note"] == "second"


def test_a_reminder_belongs_to_the_machine_it_was_made_on_and_its_cancel_reaches_the_other(server, two):
    a, b = two
    write_schedule(a, [{"id": "r1", "note": "call", "dueAtIso": "2027-01-01T09:00:00+00:00"}])
    sync(a, "schedule")
    sync(b, "schedule")
    got = schedule(b)[0]
    assert got[machine.FIELD] == machine.machine_id(a)
    assert machine.is_mine(a, got) and not machine.is_mine(b, got)
    reminder_tombstones.mark_cancelled(a, "r1")
    write_schedule(a, [])
    sync(a, "schedule")
    sync(b, "schedule")
    assert schedule(b) == [] and "r1" in reminder_tombstones.cancelled_ids(b)


def test_a_copy_restored_on_a_new_machine_takes_the_shared_version(server, two):
    a, b = two
    write_schedule(a, [{"id": "r1", "note": "kept", "dueAtIso": "2027-01-01T09:00:00+00:00"}])
    sync(a, "schedule")
    write_schedule(b, [{"id": "r1", "note": "restored from a backup", "dueAtIso": "2027-01-01T09:00:00+00:00"}])
    sync(b, "schedule")
    assert schedule(b)[0]["note"] == "kept" and schedule(b)[0][machine.FIELD] == machine.machine_id(a)


def test_his_caldav_events_stay_on_their_machine_and_a_deleted_event_goes_everywhere(server, two):
    a, b = two
    event, _created = user_calendar.add(a, {"title": "Dentist", "start": "2027-01-05T10:00:00+00:00"})
    events = user_calendar._load(a)
    events.append({**event, "id": "cal1", "title": "From CalDAV", "source": "caldav:owner"})
    user_calendar._save(a, events)
    sync(a, "calendar")
    sync(b, "calendar")
    assert [e["title"] for e in user_calendar.all_events(b)] == ["Dentist"]
    assert user_calendar.all_events(b)[0][machine.FIELD] == machine.machine_id(a)
    user_calendar.delete(a, event["id"])
    sync(a, "calendar")
    sync(b, "calendar")
    assert user_calendar.all_events(b) == []
    assert [e["title"] for e in user_calendar.all_events(a)] == ["From CalDAV"]


def test_what_he_dismissed_on_either_machine_is_dismissed_on_both(server, two):
    a, b = two
    matters.dismiss(a, "Bitly Terms of Service")
    matters.dismiss(b, "CX trends session")
    for ws in (a, b, a):
        sync(ws, "matters")
    assert sorted(matters.dismissed(a)) == sorted(matters.dismissed(b)) == ["Bitly Terms of Service", "CX trends session"]


def test_an_unreadable_file_is_left_alone_and_the_server_too(server, two):
    a, _b = two
    write_schedule(a, [{"id": "r1", "note": "x", "dueAtIso": "2027-01-01T09:00:00+00:00"}])
    sync(a, "schedule")
    before = json.dumps(server)
    (Path(a) / "schedule.json").write_text("{broken", encoding="utf-8")
    sync(a, "schedule")
    assert json.dumps(server) == before and (Path(a) / "schedule.json").read_text(encoding="utf-8") == "{broken"


def test_with_no_server_nothing_is_lost(server, two, monkeypatch):
    a, b = two
    from app.plugins import companion_api

    real_get = companion_api.get_mine

    async def down(_path):
        raise OSError("unreachable")

    monkeypatch.setattr(companion_api, "get_mine", down)
    write_schedule(a, [{"id": "r1", "note": "x", "dueAtIso": "2027-01-01T09:00:00+00:00"}])
    assert not asyncio.run(state_sync.sync_store(a, "schedule"))
    monkeypatch.setattr(companion_api, "get_mine", real_get)
    sync(a, "schedule")
    sync(b, "schedule")
    assert [r["id"] for r in schedule(b)] == ["r1"]
