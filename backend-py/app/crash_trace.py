"""A hard crash leaves its stack in a file (plan 1d, 2026-12-30).

On 29.12.2026 the backend went away with neither an exit code nor a traceback in the log. faulthandler writes the stack
of every thread on a fatal error (an access violation, a fatal Python error, an abort) into crash-<name>.log in the logs
folder: next to the workspace (RoCat: <data>\\caroline\\logs) when it exists, else the workspace's own logs folder.
"""

from __future__ import annotations

import faulthandler
import os
import time
from pathlib import Path

_file = None  # kept open for the life of the process: faulthandler writes into it at the moment of the crash


def logs_dir(workspace_dir: str | os.PathLike[str]) -> Path:
    beside = Path(workspace_dir).parent / "logs"
    return beside if beside.is_dir() else Path(workspace_dir) / "logs"


def enable(workspace_dir: str | os.PathLike[str], name: str) -> Path | None:
    """Turns faulthandler on into crash-<name>.log; returns the file, or None when it cannot be opened."""
    global _file
    try:
        d = logs_dir(workspace_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"crash-{name}.log"
        _file = open(path, "a", encoding="utf-8")
        _file.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} pid {os.getpid()} started\n")
        _file.flush()
        faulthandler.enable(file=_file, all_threads=True)
        return path
    except Exception:  # noqa: BLE001 -- a diagnostic must never stop the start
        return None
