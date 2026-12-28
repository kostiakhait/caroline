"""supervisor /status says "ok" once the backend of this start answered (RoCat trusts downloaded code of the builder's Caroline only
then: 2026-12-28, without the field every release of hers was taken for code that never came up).
Run: python -m pytest test_supervisor_status_ok.py -q"""
import asyncio
import types

import supervisor as sv


class FakeHttp:
    def __init__(self, answers: bool):
        self.answers = answers
        self.calls = 0

    async def get(self, url, timeout=None):
        self.calls += 1
        if not self.answers:
            raise OSError("connection refused")
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"tabs": []})


def running(answers: bool) -> sv.Supervisor:
    s = sv.Supervisor()
    s._process = types.SimpleNamespace(returncode=None, pid=1)
    s._http = FakeHttp(answers)
    return s


def test_not_ok_until_the_backend_answers_then_ok(monkeypatch):
    s = running(False)
    monkeypatch.setattr(sv, "supervisor", s)
    assert asyncio.run(sv.get_status()).body.startswith(b'{"ok":false')     # asked, no answer
    s._http.answers = True
    assert asyncio.run(sv.get_status()).body.startswith(b'{"ok":true')      # the look at /status itself finds it up
    calls = s._http.calls
    asyncio.run(sv.get_status())
    assert s._http.calls == calls                                            # once up, /status does not ask again


def test_a_failed_poll_takes_ok_back_and_a_stopped_backend_is_never_ok():
    s = running(True)
    asyncio.run(s.check_once())
    assert s.status()["ok"] is True
    s._http.answers = False
    s._grace_until = float("inf")                                            # no restart from this test
    asyncio.run(s.check_once())
    assert s.status()["ok"] is False
    s._http.answers = True
    asyncio.run(s.check_once())
    s._process.returncode = 1
    assert s.status()["ok"] is False
