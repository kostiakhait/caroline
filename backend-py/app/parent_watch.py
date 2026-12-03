"""macOS has no PR_SET_PDEATHSIG (2026-12-02): a process that must not outlive its parent watches for it and, once
it is gone, ends its own process group (itself and what it started in it)."""

from __future__ import annotations

import os
import signal
import threading
import time


def end_with_parent(poll_s: float = 1.0) -> None:
    parent = os.getppid()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(poll_s)
        if os.getpgrp() == os.getpid():
            os.killpg(os.getpid(), signal.SIGKILL)
        os.kill(os.getpid(), signal.SIGKILL)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()
