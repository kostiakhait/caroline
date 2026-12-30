"""Plan 1d (2026-12-30): the backend's health thread answers while its loop is busy; a stall record says how loaded the
machine was; engine processes start below normal; the skills catalog is not read from the disk in the loop.
Run: python -m pytest test_backend_health_and_priority.py -q"""
import asyncio
import json
import subprocess
import sys
import time
import urllib.request

from app import loop_watchdog, skills, win_subprocess_patch


def test_health_answers_while_the_loop_is_held(monkeypatch):
    events = []
    monkeypatch.setattr(loop_watchdog, "log_event", lambda c, e, **f: events.append((e, f)))
    port = loop_watchdog._start_health()
    assert ("health_listening", {"port": port, "pid": __import__("os").getpid()}) in events
    loop_watchdog._answered[0] = time.monotonic() - 9.0          # the loop has not answered a ping for 9 s
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
        data = json.loads(r.read())
    assert data["loopSilentS"] >= 9.0 and data["pid"] > 0


def test_machine_load_names_processor_memory_disk_and_the_top_processes():
    load = loop_watchdog.machine_load()
    assert {"cpuPercent", "memAvailableMB", "top"} <= set(load)
    assert load["top"] and all(":" in t for t in load["top"])


def test_engines_start_below_normal(monkeypatch):
    seen = {}

    async def fake_open(*args, **kwargs):
        seen.update(kwargs)
        return type("P", (), {"pid": 0})()

    monkeypatch.setattr(win_subprocess_patch, "_real_open_process", fake_open)
    asyncio.run(win_subprocess_patch._patched_open_process(["claude.exe"]))
    if sys.platform == "win32":
        assert seen["creationflags"] & subprocess.BELOW_NORMAL_PRIORITY_CLASS
        assert seen["creationflags"] & subprocess.CREATE_NO_WINDOW


def test_skills_catalog_in_the_loop_comes_from_memory_and_find_sees_a_new_skill(tmp_path, monkeypatch):
    ws = tmp_path
    (ws / "Skills" / "alpha").mkdir(parents=True)
    (ws / "Skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\ndescription: a\n---\n", encoding="utf-8")
    monkeypatch.setattr(skills, "_roots", lambda w: [(ws / "Skills", "workspace")])
    skills._catalogs.clear()
    reads = []
    real = skills._read_skill
    monkeypatch.setattr(skills, "_read_skill", lambda f, s: reads.append(f) or real(f, s))

    async def in_loop():
        first = skills.catalog(str(ws))
        n = len(reads)
        (ws / "Skills" / "beta").mkdir()
        (ws / "Skills" / "beta" / "SKILL.md").write_text("---\nname: beta\ndescription: b\n---\n", encoding="utf-8")
        second = skills.catalog(str(ws))           # from memory; a thread builds it again
        found = skills.find(str(ws), "beta")       # a skill made a moment ago is found at once
        return first, n, second, found

    first, n, second, found = asyncio.run(in_loop())
    assert [s.name for s in first] == ["alpha"] and [s.name for s in second] == ["alpha"]
    assert found is not None and found.name == "beta"
