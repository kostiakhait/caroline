"""Nothing may make Caroline think she was restarted while she runs (2026-12-14): large files are parsed once per version, and a backend
that is alive is not ended after two slow answers."""
import asyncio
import json

import supervisor
from app import file_cache, mail_reports


def test_a_file_is_parsed_once_per_version(tmp_path):
    path, calls = tmp_path / "f.json", []
    path.write_text('{"a": 1}', encoding="utf-8")

    def parse(text):
        calls.append(text)
        return json.loads(text)

    assert file_cache.read(path, parse, dict) is file_cache.read(path, parse, dict) and len(calls) == 1
    path.write_text('{"a": 22}', encoding="utf-8")
    assert file_cache.read(path, parse, dict) == {"a": 22} and len(calls) == 2
    assert file_cache.read(tmp_path / "none.json", parse, dict) == {}


def test_what_was_written_is_read_back(tmp_path):
    ws = str(tmp_path)
    mail_reports._save(ws, {"k": {"important": True}})
    assert mail_reports.load(ws) == {"k": {"important": True}}


def test_a_live_backend_survives_slow_answers(monkeypatch):
    sup = supervisor.Supervisor.__new__(supervisor.Supervisor)
    sup._consecutive_bad_checks, sup._grace_until = 0, 0.0
    restarts = []

    async def restart(reason):
        restarts.append(reason)

    monkeypatch.setattr(sup, "restart", restart, raising=False)
    monkeypatch.setattr(sup, "is_running", lambda: True, raising=False)
    for _ in range(supervisor.BAD_CHECKS_WHEN_ALIVE - 1):
        asyncio.run(sup._on_whole_process_bad_check("slow"))
    assert not restarts
    asyncio.run(sup._on_whole_process_bad_check("slow"))
    assert restarts
    restarts.clear()
    monkeypatch.setattr(sup, "is_running", lambda: False, raising=False)
    for _ in range(supervisor.BAD_CHECKS_BEFORE_ACTION):
        asyncio.run(sup._on_whole_process_bad_check("gone"))
    assert restarts
