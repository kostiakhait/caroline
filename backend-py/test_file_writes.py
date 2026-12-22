"""State files are written off the event loop, and only when what is written changed (2026-12-23, app/file_writes.py:
the SMS store, contacts, Telegram marks and the calendar watch state held the loop). Run:
python -m pytest test_file_writes.py -q"""

import asyncio
import json
import threading

from app import calendar_watch, file_writes
from app.plugins import companion_sms_store


def test_a_write_from_the_loop_happens_on_another_thread_and_keeps_the_newest(tmp_path, monkeypatch):
    path = tmp_path / "seen.json"
    threads = []
    real = file_writes._write_now

    def spy(p, text):
        threads.append(threading.current_thread() is threading.main_thread())
        return real(p, text)

    monkeypatch.setattr(file_writes, "_write_now", spy)

    async def scenario():
        for n in range(5):
            file_writes.write_text_soon(path, json.dumps({"n": n}))
        await file_writes.flush()

    asyncio.run(scenario())
    assert json.loads(path.read_text(encoding="utf-8")) == {"n": 4}
    assert threads and not any(threads)          # never on the loop's own thread


def test_the_same_text_is_not_written_again(tmp_path):
    path = tmp_path / "state.json"

    async def scenario():
        first = await file_writes.write_json(path, {"a": 1})
        again = await file_writes.write_json(path, {"a": 1})
        changed = await file_writes.write_json(path, {"a": 2})
        return first, again, changed

    assert asyncio.run(scenario()) == (True, False, True)
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 2}


def test_a_synchronous_save_is_known_to_the_off_loop_writer(tmp_path):
    store = {"devices": {"d": {"messages": [1]}}}
    companion_sms_store.save_store(str(tmp_path), store)
    store["devices"]["d"]["messages"].append(2)
    asyncio.run(companion_sms_store.save_store_async(str(tmp_path), store))
    assert companion_sms_store.load_store(str(tmp_path))["devices"]["d"]["messages"] == [1, 2]
    companion_sms_store.save_store(str(tmp_path), {"devices": {}})
    assert companion_sms_store.load_store(str(tmp_path)) == {"devices": {}}


def test_the_calendar_watch_state_is_saved_off_the_loop(tmp_path):
    asyncio.run(calendar_watch.save_async(str(tmp_path), {"readAt": 1.0}))
    assert calendar_watch.load(str(tmp_path)) == {"readAt": 1.0}
