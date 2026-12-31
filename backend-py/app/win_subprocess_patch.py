"""Monkey-patches anyio.open_process to default creationflags to
CREATE_NO_WINDOW on Windows whenever the caller doesn't specify one --
without this, claude_agent_sdk's own claude.exe spawn (vendored
third-party code, not ours to edit directly -- see
_internal/transport/subprocess_cli.py's own `anyio.open_process(cmd,
stdin=PIPE, stdout=PIPE, stderr=stderr_dest, cwd=..., env=..., user=...)`
call, which never passes creationflags) flashes/holds open a visible
console window every time a fresh CLI subprocess is spawned. This whole
backend runs under pythonw.exe (no console of its own), so Windows
auto-allocates one for any console-subsystem child unless told not to.
Confirmed live (2026-09-09) as the actual remaining source of console-
window flashing after the 4 in-house subprocess-spawn call sites
(subscription_mode.py, native_exe.py, screenshot_plugin.py,
local_tts_launcher.py) were already fixed directly -- a fresh claude.exe
gets spawned on every ChatSession._run_loop() restart, and dehydration
forces one after EVERY turn across every open tab, so this was the
dominant source, not a minor contributor as first assumed.

anyio.open_process is looked up as a plain module attribute at call time
(`import anyio; anyio.open_process(...)`), so reassigning it here before
anything spawns a query() is enough to transparently intercept every
caller, SDK included -- no vendored file edited, survives an SDK upgrade
as long as it keeps calling anyio.open_process the same way. Must be
applied before app.chat_session (or anything else that imports
claude_agent_sdk) ever actually spawns a subprocess -- call apply() once,
as early as possible in main.py/run_server.py.

2026-12-30 (plan 1d, owner: "anything may load the machine; the backend's dispatcher must have the higher priority"):
every engine process (claude.exe, codex) starts below normal priority, processor and disk. Everything it runs inherits
that: the tools of a turn, background executors, an agent's Blender, builds and renders. On Windows a child inherits the
below-normal class; on macOS and Linux the nice value.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import anyio

from app import session_context

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
_NICE_BELOW_NORMAL = 10
_real_open_process = anyio.open_process
_applied = False


async def _patched_open_process(*args: Any, **kwargs: Any) -> Any:
    if _NO_WINDOW and "creationflags" not in kwargs:
        kwargs["creationflags"] = _NO_WINDOW
    if _BELOW_NORMAL:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | _BELOW_NORMAL
    # Linux port (2026-10-05): makes the spawned claude/codex CLI process the
    # leader of its own new process group, so _force_kill_underlying_cli_
    # process's POSIX branch (chat_session.py) can os.killpg the whole tree
    # instead of just the one pid -- same reasoning as supervisor.py's own
    # identical fix for run_server.py's own spawn, see that file's doc
    # comment on _kill_pid for the full incident this guards against.
    if sys.platform != "win32" and "start_new_session" not in kwargs:
        kwargs["start_new_session"] = True
    process = await _real_open_process(*args, **kwargs)
    # Bug fix (2026-09-15, "Стоп должен срабатывать ВСЕГДА"): report the
    # real pid straight back to whichever ChatSession just asked for it
    # (via session_context.set_cli_pid_sink, set right before connect())
    # -- see get_cli_pid_sink's own docstring for why this replaced
    # introspecting the SDK's private transport internals at stop-time.
    # Best-effort: a missing sink or pid (context var unset, or this
    # process object not actually exposing one) is not fatal here, Stop's
    # own fallback chain still has other legs.
    pid = getattr(process, "pid", None)
    if pid:
        lower_priority(pid)
    sink = session_context.get_cli_pid_sink()
    if sink is not None and pid:
        try:
            sink(pid)
        except Exception:
            pass
    return process


def lower_priority(pid: int) -> None:
    """Below normal for the disk too (Windows), and the nice value elsewhere; best effort, never a condition."""
    try:
        if sys.platform == "win32":
            import psutil

            psutil.Process(pid).ionice(psutil.IOPRIO_LOW)
        else:
            os.setpriority(os.PRIO_PROCESS, pid, _NICE_BELOW_NORMAL)
    except Exception:  # noqa: BLE001
        pass


def apply() -> None:
    global _applied
    if _applied:
        return
    anyio.open_process = _patched_open_process
    _applied = True
