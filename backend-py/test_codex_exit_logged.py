"""When Codex ends at once, the reason is in the log: its exit code and its last stderr lines, read off the event loop
after the process is gone (2026-12-31: the error said only "codex process ended:" -- stdout closed before stderr was read;
on an x86_64 Android the app's seccomp had killed it with SIGSYS)."""

import asyncio
import os
import sys
import threading

from app.engines import codex_rpc


def test_exit_code_and_stderr_are_logged(monkeypatch):
    events = []
    done = threading.Event()

    def log_event(component, event, **kw):
        if event == "codex_process_exited":
            events.append(kw)
            done.set()

    monkeypatch.setattr(codex_rpc, "log_event", log_event)

    async def run():
        closed = asyncio.Event()
        client = codex_rpc.CodexRpcClient(
            [sys.executable, "-c", "import sys; sys.stderr.write('bad start: poll\\n'); sys.exit(3)"],
            dict(os.environ), on_notification=lambda m, p: None, on_server_request=None, on_closed=closed.set,
        )
        client.start()
        await closed.wait()

    asyncio.run(run())
    assert done.wait(30)
    assert events[0]["returncode"] == 3
    assert any("bad start: poll" in line for line in events[0]["stderr_tail"])
