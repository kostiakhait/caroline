"""A busy backend is alive, not hung (plan 1d, owner 2026-12-30: a loaded machine must never cost a restart); what the
supervisor writes when the backend does not answer or exits. Run: python -m pytest test_supervisor_busy_backend.py -q"""
import asyncio
import json
import types

import supervisor as sv


class Http:
    """/api/status times out; the health thread answers or not."""

    def __init__(self, health: bool):
        self.health = health

    async def get(self, url, timeout=None):
        if url.endswith("/api/status"):
            raise TimeoutError("loop busy")
        if not self.health:
            raise OSError("refused")
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"pid": 7, "loopSilentS": 12.5})


def sup(health: bool, events):
    s = sv.Supervisor()
    s._process = types.SimpleNamespace(returncode=None, pid=7)
    s._http = Http(health)
    s._health_port = 50000
    s._grace_until = 0.0
    return s


def test_busy_backend_whose_health_thread_answers_is_never_counted_against(monkeypatch):
    events = []
    monkeypatch.setattr(sv, "log_event", lambda c, e, **f: events.append((e, f)))
    s = sup(True, events)
    restarts = []

    async def no_restart(reason):
        restarts.append(reason)
        return True

    s.restart = no_restart
    for _ in range(sv.BAD_CHECKS_WHEN_ALIVE + 3):
        asyncio.run(s.check_once())
    assert restarts == [] and s._consecutive_bad_checks == 0
    busy = [f for e, f in events if e == "backend_busy"]
    assert busy and busy[0]["loop_silent_s"] == 12.5 and "TimeoutError" in busy[0]["reason"]


def test_without_a_health_answer_the_check_counts_and_says_the_exception(monkeypatch):
    events = []
    monkeypatch.setattr(sv, "log_event", lambda c, e, **f: events.append((e, f)))
    s = sup(False, events)
    asyncio.run(s.check_once())
    bad = [f for e, f in events if e == "bad_check"]
    assert s._consecutive_bad_checks == 1 and "TimeoutError" in bad[0]["reason"] and bad[0]["waited_s"] is not None


class Proc:
    def __init__(self, pid, code, lines):
        self.pid, self.returncode, self._lines = pid, None, [l.encode() + b"\n" for l in lines]
        self._code = code
        self.stdout = self

    async def readline(self):
        return self._lines.pop(0) if self._lines else b""

    async def wait(self):
        self.returncode = self._code
        return self._code


def test_exit_record_has_code_time_and_last_lines_and_the_health_port_is_taken(monkeypatch, capsys):
    events = []
    monkeypatch.setattr(sv, "log_event", lambda c, e, **f: events.append((e, f)))
    s = sv.Supervisor()
    p = Proc(41, 3221225477, ["starting", json.dumps({"component": "engine", "event": "health_listening", "port": 51234}), "last words"])
    s._process = p
    s._tails[41] = sv.collections.deque(maxlen=sv.TAIL_LINES)
    s._started[41] = 0.0
    asyncio.run(s._pump_output(p))
    assert s._health_port == 51234
    rec = [f for e, f in events if e == "backend_exited"][0]
    assert rec["exit_code"] == 3221225477 and rec["last_lines"][-1] == "last words" and rec["ended_by_supervisor"] is None


def test_a_backend_the_supervisor_ended_says_why():
    s = sv.Supervisor()
    s._process = types.SimpleNamespace(returncode=None, pid=99)
    killed = []
    sv._kill_pid, real = (lambda pid: killed.append(pid)), sv._kill_pid
    try:
        s.stop(why="/stop from 127.0.0.1:5 (Go-http-client/1.1)")
    finally:
        sv._kill_pid = real
    assert killed == [99] and s._killed[99].startswith("/stop from")
