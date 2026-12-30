"""app/file_mirror.py: a state file read inside the event loop comes from memory (plan 1d, 2026-12-30: on 29.12 a stat()
or read_text() here held the loop for 3-16 s under load). Run: python -m pytest test_file_mirror.py -q"""
import asyncio
import json

from app import file_cache, file_mirror


def setup_function(_):
    file_mirror._reset_for_tests()


async def _in_loop(fn, *args):
    return fn(*args)


def loop_read(path):
    return asyncio.run(_in_loop(file_mirror.read_text, path))


def test_in_the_loop_a_change_by_another_process_is_seen_after_the_watcher_looked(tmp_path):
    p = tmp_path / "schedule.json"
    p.write_text("one", encoding="utf-8")
    assert loop_read(p) == "one"                 # the first read: from the disk
    p.write_text("two!", encoding="utf-8")        # another process writes
    assert loop_read(p) == "one"                 # the loop does not touch the disk
    assert file_mirror.refresh_once() != []
    assert loop_read(p) == "two!"


def test_a_write_of_ours_is_seen_at_once(tmp_path):
    p = tmp_path / "track-importance.json"
    p.write_text("{}", encoding="utf-8")
    assert loop_read(p) == "{}"
    p.write_text('{"a": 1}', encoding="utf-8")
    file_mirror.note_written(p, '{"a": 1}')
    assert loop_read(p) == '{"a": 1}'
    file_mirror.refresh_once()                   # the watcher takes the real version and keeps the same text
    assert loop_read(p) == '{"a": 1}'


def test_the_watcher_never_puts_back_text_older_than_a_write_of_ours(tmp_path, monkeypatch):
    p = tmp_path / "f.json"
    p.write_text("old", encoding="utf-8")
    assert loop_read(p) == "old"
    p.write_text("older-on-disk", encoding="utf-8")
    real = file_mirror._read_disk

    def read_then_we_write(key):
        entry = real(key)                        # the watcher has read the disk ...
        file_mirror.note_written(p, "ours")      # ... and a write of ours lands before it stores what it read
        return entry

    monkeypatch.setattr(file_mirror, "_read_disk", read_then_we_write)
    file_mirror.refresh_once()
    monkeypatch.setattr(file_mirror, "_read_disk", real)
    assert loop_read(p) == "ours"


def test_missing_removed_and_changed_in_place(tmp_path):
    p = tmp_path / "tab-session-4.json"
    assert loop_read(p) is None
    p.write_text("x", encoding="utf-8")
    file_mirror.note_written(p, "x")
    assert loop_read(p) == "x"
    p.unlink()
    file_mirror.note_removed(p)
    assert loop_read(p) is None
    led = tmp_path / "ledger.jsonl"
    led.write_text("a\n", encoding="utf-8")
    assert loop_read(led) == "a\n"
    with open(led, "a", encoding="utf-8") as f:
        f.write("b\n")
    file_mirror.note_changed(led)                # an append of ours: the next read goes to the disk
    assert loop_read(led) == "a\nb\n"


def test_outside_the_loop_the_disk_is_read_and_memory_follows(tmp_path):
    p = tmp_path / "f.json"
    p.write_text("1", encoding="utf-8")
    assert loop_read(p) == "1"
    p.write_text("22", encoding="utf-8")
    assert file_mirror.read_text(p) == "22"      # a worker thread or start-up code: straight from the disk
    assert loop_read(p) == "22"


def test_file_cache_parses_once_per_text(tmp_path):
    p = tmp_path / "topics.json"
    p.write_text('{"n": 1}', encoding="utf-8")
    calls = []

    def parse(text):
        calls.append(text)
        return json.loads(text)

    async def twice():
        return file_cache.read(p, parse, dict), file_cache.read(p, parse, dict)

    a, b = asyncio.run(twice())
    assert a == {"n": 1} and a is b and len(calls) == 1
    file_cache.remember(p, parse, {"n": 2}, '{"n": 2}')
    p.write_text('{"n": 2}', encoding="utf-8")
    assert asyncio.run(_in_loop(file_cache.read, p, parse, dict)) == {"n": 2}
    assert len(calls) == 1
