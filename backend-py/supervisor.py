"""Standalone process supervisor for Caroline's backend (run_server.py).

Per explicit instruction (2026-09-27): decouples backend-process lifecycle
management from the WPF frontend -- previously spread across
Native/BackendProcess.cs (spawn/kill), Native/BackendHealthWatchdog.cs
(external health polling, both whole-process and per-tab), and
MainWindow.xaml.cs's RestartBackend/RecoverTab (rate-limited restart
policy) -- into a plain Python process exposing an HTTP control API. Motive
(stated directly): "поможет в будущем отделить визуальный супервизор от
бэкенда" -- a future non-WPF (e.g. headless Linux) launcher can drive this
exact same HTTP surface instead of a from-scratch reimplementation of
process supervision in C#/.NET, which is Windows-only by construction.

This file is deliberately a standalone entry point, NOT part of the `app`
package's own import graph (only app.logging_setup, a genuinely dependency-
free module) -- a broken/uninstallable heavy dependency in the real
backend (app.main's own huge import list) must not also break the
supervisor's own ability to report that and try to restart it. Spawned
once by the WPF app (Native/SupervisorClient.cs, mirroring how
BackendProcess.cs used to spawn run_server.py directly) and lives for the
app's whole session; spawns and owns run_server.py itself, autonomously
(its own health-poll loop runs regardless of whether any HTTP client is
even connected -- the API is for external observability/manual control,
never the only reason recovery happens).

Ported 1:1 where a direct equivalent existed on the C# side (rate-limit
constants, grace windows, bad-check thresholds); see each constant's own
comment for exactly which C# original it mirrors.
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.logging_setup import log_event  # noqa: E402
from app.origin_guard import is_cross_origin_browser_request, is_foreign_host  # noqa: E402
import faulthandler  # noqa: E402

try:
    faulthandler.enable(all_threads=True)  # a hard crash of the supervisor leaves its stack in supervisor.log (its stderr)
except Exception:  # noqa: BLE001 -- pythonw without a stderr: nothing to write into, start anyway
    pass

# --- Layout -------------------------------------------------------------
# CarolineInstaller.AppPaths' layout: Root/app-<hash>/backend-py/
# supervisor.py (this file) and run_server.py (sibling); Root/art/...;
# Root/runtime/... -- see BackendProcess.cs's own comments for the
# original reasoning behind each of the sibling paths below, now ported
# here since this file, not that one, spawns run_server.py. Computed from
# this file's own location (self-sufficient) rather than requiring a
# launcher to pass it in -- CAROLINE_APP_ROOT is still honored as an
# override for dev/test runs where this file isn't at its normal installed
# depth.
_BACKEND_PY_DIR = Path(__file__).resolve().parent
_APP_DIR = _BACKEND_PY_DIR.parent  # Root/app-<hash>/
_ROOT_DIR = Path(os.environ["CAROLINE_APP_ROOT"]) if os.environ.get("CAROLINE_APP_ROOT") else _APP_DIR.parent

BACKEND_PORT = int(os.environ.get("CAROLINE_PORT", "48765"))
# New port, deliberately not 48765 (the backend's own app/chat API) or 8767
# (AppBrowserHost) -- see this project's own port registry discussion.
SUPERVISOR_PORT = int(os.environ.get("CAROLINE_SUPERVISOR_PORT", "48766"))

# Mirrors MainWindow.xaml.cs's MaxBackendRestartsPerWindow/BackendRestartWindow
# exactly (RestartBackend's own doc comment: "a handful of quick auto-restarts
# are fine (transient), but a backend that keeps crashing needs a human").
MAX_RESTARTS_PER_WINDOW = 5
RESTART_WINDOW_S = 10 * 60

# Mirrors BackendHealthWatchdog.cs's CheckInterval/BadChecksBeforeAction/
# StartupGraceWindow/StuckTurnMs exactly -- see that file's own doc comment
# for the two separate real incidents each constant's value came from.
CHECK_INTERVAL_S = 30
BAD_CHECKS_BEFORE_ACTION = 2
# A backend whose process is alive is busy far more often than hung (2026-12-14: killed after two slow answers, in the middle of the
# owner's work, and she told him she had been restarted). It is ended only after this many unanswered checks in a row, about 6 minutes.
BAD_CHECKS_WHEN_ALIVE = 10
STARTUP_GRACE_S = 10 * 60
STUCK_TURN_MS = 5 * 60_000

# Logging only (2026-12-30, plan 1d): the backend's last lines kept for its exit record, and when a /status of this supervisor
# counts as slow enough to write down.
TAIL_LINES = 40
MAX_TAIL_LINE_CHARS = 600
SLOW_STATUS_S = 0.5


def _set_parent_death_signal() -> None:
    """Linux (macOS watches from inside the process instead, see app/parent_watch.py): ask the kernel to SIGKILL this process when its parent dies.

    Signal handlers in the parent can't cover this -- a GUI host (Avalonia on
    X11) may exit on SIGTERM without running any managed cleanup, and SIGKILL
    can never be caught at all. PR_SET_PDEATHSIG is enforced by the kernel
    regardless of how the parent dies. Called in the child right after
    spawn (preexec_fn) and at this process's own startup, so both
    supervisor.py and the backend it owns are covered.
    """
    if sys.platform == "darwin":
        return

    import ctypes
    import signal

    # a phone (RoCat for Android, app/phone.py) has Bionic, whose C library is libc.so
    libc = ctypes.CDLL("libc.so" if os.environ.get("CAROLINE_PLATFORM") == "android" else "libc.so.6", use_errno=True)
    PR_SET_PDEATHSIG = 1
    libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL)


def _resolve_pythonw_exe() -> str:
    """Mirrors BackendProcess.cs's ResolvePythonwExe: prefer the
    installer's own isolated embeddable Python (a sibling of the app's own
    install dir), fall back to "pythonw" on PATH for dev/debug runs where
    the installer was never involved.

    Linux port (2026-10-05): there is no windowless/console distinction on
    Linux the way "pythonw" vs "python" exists on Windows (no console ever
    gets auto-allocated for a spawned process the way Windows does for a
    console-subsystem child) -- this collapses to a single bundled
    `python3`, falling back to "python3" on PATH for the same dev/debug
    reason as the Windows branch."""
    # A host (RoCat) keeps the runtime apart from the application (a downloaded part of its own) and names the interpreter:
    # CAROLINE_PYTHON_PATH. A standalone install does not set it before this point (the defaults below are made for the child).
    host = os.environ.get("CAROLINE_PYTHON_PATH")
    if host and os.environ.get("CAROLINE_HOSTED") and os.path.exists(host):
        if sys.platform == "win32":
            w = Path(host).with_name("pythonw.exe")
            return str(w if w.exists() else host)
        return host
    if sys.platform != "win32":
        isolated = _ROOT_DIR / "runtime" / "python" / "bin" / "python3"
        return str(isolated) if isolated.exists() else "python3"
    isolated = _ROOT_DIR / "runtime" / "python" / "pythonw.exe"
    return str(isolated) if isolated.exists() else "pythonw"


def _child_env() -> dict[str, str]:
    """Same env vars BackendProcess.cs used to set on the child process --
    see its own comments for why each is a SIBLING of the app dir, never
    inside it (survives the app dir being fully replaced on every update).

    Linux port (2026-10-05): no ".exe" suffix on any of these on non-Windows,
    and no CAROLINE_NATIVEHOST_EXE_PATH at all there -- Phase 3 of the Linux
    port (see docs/LINUX_PORT_PLAN.md) runs the embedded-browser host
    in-process inside backend-py itself via Playwright, there is no separate
    exe to launch, so app_browser_plugin.py's own Linux branch never reads
    this var in the first place."""
    env = dict(os.environ)
    # A value already in the environment wins: a hosted desktop (Xopek) keeps the big animation models once per host,
    # outside the app dir, and says where they are through these two variables.
    env.setdefault("CAROLINE_MODELS_DIR", str(_ROOT_DIR / "art" / "models"))
    env.setdefault("CAROLINE_WHISPER_MODEL_PATH", str(_ROOT_DIR / "art" / "whisper-model"))
    # The runtime paths below are defaults: a value the host (RoCat) already put in the environment wins.
    env["CAROLINE_PORT"] = str(BACKEND_PORT)
    if sys.platform == "win32":
        env.setdefault("CAROLINE_FFMPEG_PATH", str(_ROOT_DIR / "runtime" / "ffmpeg" / "ffmpeg.exe"))
        env.setdefault("CAROLINE_CODEX_PATH", str(_ROOT_DIR / "runtime" / "codex" / "bin" / "codex-app-server.exe"))
        env.setdefault("CAROLINE_PYTHON_PATH", str(_ROOT_DIR / "runtime" / "python" / "python.exe"))
        # app/signal_channel.py's signal-cli daemon (runtime + tool).
        env.setdefault("CAROLINE_JAVA_HOME", str(_ROOT_DIR / "runtime" / "java"))
        env.setdefault("CAROLINE_SIGNAL_CLI_BAT", str(_ROOT_DIR / "runtime" / "signal-cli" / "bin" / "signal-cli.bat"))
    elif sys.platform == "darwin":
        runtime = _ROOT_DIR / "runtime"
        env.setdefault("CAROLINE_FFMPEG_PATH", str(runtime / "ffmpeg" / "ffmpeg"))
        env.setdefault("CAROLINE_CODEX_PATH", str(runtime / "codex" / "bin" / "codex-app-server"))
        env.setdefault("CAROLINE_PYTHON_PATH", str(runtime / "python" / "bin" / "python3"))
        env.setdefault("CAROLINE_JAVA_HOME", str(runtime / "java"))
        env.setdefault("CAROLINE_SIGNAL_CLI_BAT", str(runtime / "signal-cli" / "bin" / "signal-cli"))
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_ROOT_DIR / "browsers"))
        # An application started from the Finder gets a bare PATH: the bundled tools go first (a Mac without the
        # developer tools has no git of its own), then what the owner has installed.
        env.setdefault("GIT_EXEC_PATH", str(runtime / "git" / "libexec" / "git-core"))
        env.setdefault("GIT_TEMPLATE_DIR", str(runtime / "git" / "share" / "git-core" / "templates"))
        env["PATH"] = os.pathsep.join([
            str(runtime / "git" / "bin"), str(runtime / "ffmpeg"), str(runtime / "python" / "bin"),
            env.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin",
        ])
    else:
        env.setdefault("CAROLINE_FFMPEG_PATH", str(_ROOT_DIR / "runtime" / "ffmpeg" / "ffmpeg"))
        env.setdefault("CAROLINE_CODEX_PATH", str(_ROOT_DIR / "runtime" / "codex" / "bin" / "codex-app-server"))
        env.setdefault("CAROLINE_PYTHON_PATH", str(_ROOT_DIR / "runtime" / "python" / "bin" / "python3"))
        # signal-cli's "-Linux-native" build (see linux-shell/provision_
        # runtime.sh) is a self-contained GraalVM native-image binary --
        # no JRE, so no CAROLINE_JAVA_HOME here; app/signal_channel.py's
        # own _require_tooling() only checks JAVA_HOME on win32.
        env.setdefault("CAROLINE_SIGNAL_CLI_BAT", str(_ROOT_DIR / "runtime" / "signal-cli" / "signal-cli"))
    return env


def _kill_pid(pid: int) -> None:
    """A forceful, whole-tree kill of a single OS pid -- used for both the
    whole backend process and one tab's own stuck cliProcessPid. Windows
    path mirrors BackendProcess.cs's own taskkill fallback (and
    chat_session.py's _force_kill_underlying_cli_process, which already
    does the identical thing for the SAME reason: a graceful stop that
    doesn't reliably land).

    Linux port (2026-10-05), bug fix: the POSIX branch used to call
    os.kill(pid, SIGKILL) on just that one pid -- NOT a tree kill despite
    this function's own docstring/callers assuming one (confirmed by this
    file's own Linux-port audit). A plain SIGKILL leaves every grandchild
    (e.g. a stuck claude.exe/codex-app-server spawned BY run_server.py)
    orphaned and running. os.killpg targets the whole process GROUP instead
    -- this only works because Supervisor.start() now passes
    start_new_session=True on POSIX, which makes run_server.py the leader of
    its own fresh group that every descendant inherits, exactly mirroring
    what taskkill's own /T flag already does via the Windows job/process-tree
    walk."""
    if sys.platform == "win32":
        subprocess.Popen(
            ["taskkill.exe", "/F", "/T", "/PID", str(pid)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    else:
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass


class Supervisor:
    """Owns run_server.py's whole lifecycle: spawn, autonomous health
    polling (whole-process AND per-tab), and rate-limited restart -- ported
    from BackendProcess.cs + BackendHealthWatchdog.cs +
    MainWindow.RestartBackend/RecoverTab (all retired on the C# side, see
    those files' own 2026-09-27 removal notes)."""

    def __init__(self) -> None:
        self._process: asyncio.subprocess.Process | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._intentional_stop = False
        self._restart_timestamps: list[float] = []
        self._last_restart_reason: str | None = None
        self._last_restart_at: float | None = None
        self._grace_until = 0.0
        self._consecutive_bad_checks = 0
        # Whether the backend of this start answered its /api/status at the last look: /status says it as "ok", which a host
        # (RoCat) waits for before it trusts downloaded code (2026-12-28: without it every release of the builder's Caroline
        # was taken for code that never came up and RoCat went back to its package's copy).
        self._backend_answered = False
        # Per-tab bookkeeping, keyed by tabId -- populated/pruned purely
        # from what /api/status's own tabs[] reports each poll, so (unlike
        # BackendHealthWatchdog's one-object-per-open-tab design) nothing
        # needs to be pushed here when a tab opens/closes on the WPF side.
        self._tab_grace_until: dict[str, float] = {}
        self._tab_last_seen: dict[str, float] = {}
        self._tab_last_recovered_at: dict[str, float] = {}
        self._http = httpx.AsyncClient(timeout=10.0)
        # The backend's own health thread (app/loop_watchdog.py) answers on this port even while its event loop is busy:
        # a busy backend is alive, not hung (owner, 2026-12-30: a loaded machine must never cost a restart).
        self._health_port: int | None = None
        # Each backend process's last lines of output and start time, written to the log when it exits; the pids this
        # supervisor ended itself, so their exit is recorded as intended.
        self._tails: dict[int, collections.deque[str]] = {}
        self._started: dict[int, float] = {}
        self._killed: dict[int, str] = {}
        # A /status of a host never waits for the backend: this one look runs in the background (2026-12-29: /status waited
        # up to 3 s on a busy backend, RoCat's own 3 s timeout ran out six times and RoCat killed her, backend and all).
        self._look_task: asyncio.Task[None] | None = None

    # --- process lifecycle -----------------------------------------------
    async def start(self) -> bool:
        entry = _BACKEND_PY_DIR / "run_server.py"
        if not entry.exists():
            log_event("supervisor", "backend_entry_missing", path=str(entry))
            return False
        pythonw = _resolve_pythonw_exe()
        log_event("supervisor", "backend_start", pythonw=pythonw, entry=str(entry))
        try:
            self._process = await asyncio.create_subprocess_exec(
                pythonw, str(entry),
                cwd=str(_BACKEND_PY_DIR),
                env=_child_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                preexec_fn=_set_parent_death_signal if sys.platform != "win32" else None,
                # Linux-port bug fix (2026-10-05): makes run_server.py the leader of its
                # own new process group so _kill_pid's os.killpg can reach its whole
                # descendant tree -- see _kill_pid's own doc comment. False (the default,
                # a no-op) on Windows; start_new_session is POSIX-only.
                start_new_session=(sys.platform != "win32"),
                stdout=asyncio.subprocess.PIPE,
                # Merged into stdout, same as BackendProcess.cs piping both
                # OutputDataReceived and ErrorDataReceived into the same
                # OutputLine event -- one interleaved-by-time stream, not two.
                stderr=asyncio.subprocess.STDOUT,
            )
        except Exception as exc:
            log_event("supervisor", "backend_start_failed", error=str(exc))
            return False
        self._intentional_stop = False
        self._grace_until = time.monotonic() + STARTUP_GRACE_S
        self._consecutive_bad_checks = 0
        self._backend_answered = False
        self._health_port = None
        self._tails[self._process.pid] = collections.deque(maxlen=TAIL_LINES)
        self._started[self._process.pid] = time.monotonic()
        log_event("supervisor", "backend_started", pid=self._process.pid)
        self._pump_task = asyncio.create_task(self._pump_output(self._process))
        return True

    async def _pump_output(self, proc: asyncio.subprocess.Process) -> None:
        """Re-emits the backend's own stdout onto THIS process's stdout,
        line by line -- logging_setup.py's own docstring is explicit that
        every log_event() call is meant to land in one combined,
        correlatable timeline (originally: piped through BackendProcess.cs
        into Logger.Log/caroline.log). Now that this file spawns the
        backend instead, preserving that property just means forwarding
        here -- Native/SupervisorClient.cs pipes THIS process's stdout into
        Logger.Log exactly as BackendProcess.cs used to pipe the backend's
        own stdout directly, so the combined timeline survives unchanged
        from the WPF app's point of view."""
        assert proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                sys.stdout.buffer.write(line)
                sys.stdout.flush()
                self._note_line(proc, line)
        except Exception as exc:
            log_event("supervisor", "output_pump_failed", error=str(exc))
        await self._log_exit(proc)

    def _note_line(self, proc: asyncio.subprocess.Process, line: bytes) -> None:
        """Keeps the last lines for the exit record and takes the health thread's port from its announcement."""
        text = line.decode("utf-8", "replace").rstrip()
        tail = self._tails.get(proc.pid)
        if tail is not None:
            tail.append(text[:MAX_TAIL_LINE_CHARS])
        if proc is self._process and '"health_listening"' in text:
            try:
                self._health_port = int(json.loads(text)["port"])
            except Exception:
                pass

    async def _log_exit(self, proc: asyncio.subprocess.Process) -> None:
        """The backend's output ended: wait for its exit code and write it with how long it ran and its last lines."""
        try:
            code = await proc.wait()
        except Exception as exc:
            log_event("supervisor", "backend_exit_unknown", pid=proc.pid, error=f"{type(exc).__name__}: {exc!r}")
            return
        started = self._started.pop(proc.pid, None)
        log_event(
            "supervisor", "backend_exited", pid=proc.pid, exit_code=code,
            ran_s=round(time.monotonic() - started, 1) if started else None,
            ended_by_supervisor=self._killed.pop(proc.pid, None), last_lines=list(self._tails.pop(proc.pid, ())),
        )

    def stop(self, why: str = "") -> None:
        log_event("supervisor", "backend_stopping", why=why, pid=self._process.pid if self._process else None)
        self._intentional_stop = True
        self._kill_backend(why or "stop")

    def _kill_backend(self, why: str) -> None:
        proc, self._process = self._process, None
        if proc is None:
            return
        if proc.returncode is None:
            self._killed[proc.pid] = why
            _kill_pid(proc.pid)

    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def restart(self, reason: str) -> bool:
        now = time.monotonic()
        self._restart_timestamps = [t for t in self._restart_timestamps if now - t <= RESTART_WINDOW_S]
        self._restart_timestamps.append(now)
        if len(self._restart_timestamps) > MAX_RESTARTS_PER_WINDOW:
            log_event("supervisor", "backend_restart_gave_up", reason=reason, count=len(self._restart_timestamps))
            return False
        log_event(
            "supervisor", "backend_restarting", reason=reason,
            attempt=len(self._restart_timestamps), max=MAX_RESTARTS_PER_WINDOW,
        )
        self._kill_backend(f"restart: {reason}")
        started = await self.start()
        if started:
            self._last_restart_reason = reason
            self._last_restart_at = time.time()
            # Same reasoning as BackendHealthWatchdog.NotifyBackendRestarted:
            # a whole-process restart means every open tab's own query() is
            # about to cold-start too -- don't judge any of them as "stuck"
            # again until they've had a fair chance to come back up.
            self._tab_grace_until = {tid: now + STARTUP_GRACE_S for tid in self._tab_grace_until}
        return started

    # --- health polling ----------------------------------------------------
    async def check_once(self) -> None:
        began = time.monotonic()
        try:
            resp = await self._http.get(f"http://127.0.0.1:{BACKEND_PORT}/api/status")
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            waited = round(time.monotonic() - began, 1)
            why = f"{type(exc).__name__}: {exc!r}"
            alive = await self._ask_health() if self.is_running() else None
            if alive is not None:
                # The process and its health thread answer: the loop is busy, not hung. Nothing is counted against it.
                self._consecutive_bad_checks = 0
                log_event(
                    "supervisor", "backend_busy", reason=f"/api/status did not respond: {why}", waited_s=waited,
                    loop_silent_s=alive.get("loopSilentS"), pid=alive.get("pid"),
                )
                return
            self._backend_answered = False
            await self._on_whole_process_bad_check(f"/api/status did not respond: {why}", waited_s=waited)
            return
        self._backend_answered = True
        self._consecutive_bad_checks = 0
        self._check_tabs(data.get("tabs") or [])

    async def _ask_health(self) -> dict[str, Any] | None:
        """The backend's health thread: its answer (pid, how long the loop has been silent) or None when it does not answer."""
        if not self._health_port:
            return None
        try:
            resp = await self._http.get(f"http://127.0.0.1:{self._health_port}/health")
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            log_event("supervisor", "health_no_answer", port=self._health_port, error=f"{type(exc).__name__}: {exc!r}")
            return None

    async def _on_whole_process_bad_check(self, reason: str, waited_s: float | None = None) -> None:
        self._consecutive_bad_checks += 1
        in_grace = time.monotonic() < self._grace_until
        log_event(
            "supervisor", "bad_check", reason=reason, waited_s=waited_s,
            count=self._consecutive_bad_checks, in_grace=in_grace, backend_running=self.is_running(),
            pid=getattr(getattr(self, "_process", None), "pid", None),
        )
        needed = BAD_CHECKS_WHEN_ALIVE if self.is_running() else BAD_CHECKS_BEFORE_ACTION
        if in_grace or self._consecutive_bad_checks < needed:
            return
        self._consecutive_bad_checks = 0
        await self.restart(reason)

    def _check_tabs(self, tabs: list[dict[str, Any]]) -> None:
        now = time.monotonic()
        seen_ids: set[str] = set()
        for tab in tabs:
            tab_id = tab.get("tabId")
            if not tab_id:
                continue
            seen_ids.add(tab_id)
            if tab_id not in self._tab_grace_until:
                self._tab_grace_until[tab_id] = now + STARTUP_GRACE_S
            self._tab_last_seen[tab_id] = now
            if now < self._tab_grace_until[tab_id]:
                continue
            turn_pending = bool(tab.get("turnPending"))
            # Bug fix (2026-10-10), confirmed live: judged by the last SDK
            # message alone, a turn whose model was writing one long reply
            # (5+ minutes, no intermediate messages, the process busy all
            # along) was taken for stuck and its CLI killed. The process's
            # own activity decides when the backend can read it -- the same
            # signal the engine's own hang check uses; the SDK-message clock
            # is only the fallback.
            idle_ms = tab.get("processIdleMs")
            last_activity_ms = idle_ms if idle_ms is not None else (tab.get("lastActivityMs") or 0)
            if not (turn_pending and last_activity_ms > STUCK_TURN_MS):
                continue
            pid = tab.get("cliProcessPid")
            if not pid:
                log_event("supervisor", "tab_frozen_no_pid", tab_id=tab_id, last_activity_ms=last_activity_ms)
                continue
            log_event("supervisor", "tab_recovering", tab_id=tab_id, pid=pid, last_activity_ms=last_activity_ms)
            _kill_pid(pid)
            self._tab_last_recovered_at[tab_id] = time.time()
            # Don't re-kill the same tab again on the very next tick, before
            # its fresh query() has had a chance to reconnect.
            self._tab_grace_until[tab_id] = now + STARTUP_GRACE_S
        # A tab no longer present in /api/status (closed on the WPF side)
        # has nothing left to track -- matches BackendHealthWatchdog's own
        # per-tab instances being Dispose()'d in CloseTabAsync, just
        # expressed as dict cleanup since nothing is pushed here anymore.
        for stale in set(self._tab_grace_until) - seen_ids:
            self._tab_grace_until.pop(stale, None)
            self._tab_last_seen.pop(stale, None)
            self._tab_last_recovered_at.pop(stale, None)

    async def poll_loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_INTERVAL_S)
            if self._intentional_stop:
                continue
            await self.check_once()

    async def look_at_backend(self) -> None:
        """One look at the backend's /api/status, for /status before the next poll: it only notes whether it answered."""
        try:
            resp = await self._http.get(f"http://127.0.0.1:{BACKEND_PORT}/api/status", timeout=3.0)
            resp.raise_for_status()
        except Exception:
            return
        self._backend_answered = True

    def look_in_background(self) -> None:
        """Starts one look_at_backend unless one is already running; /status answers without waiting for it."""
        if self._look_task is None or self._look_task.done():
            self._look_task = asyncio.create_task(self.look_at_backend())

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        recent_restarts = [t for t in self._restart_timestamps if now - t <= RESTART_WINDOW_S]
        return {
            "ok": self.is_running() and self._backend_answered,
            "backendRunning": self.is_running(),
            "backendPid": self._process.pid if self._process else None,
            "gaveUp": len(recent_restarts) > MAX_RESTARTS_PER_WINDOW,
            "restartCount": len(recent_restarts),
            "maxRestartsPerWindow": MAX_RESTARTS_PER_WINDOW,
            "restartWindowSeconds": RESTART_WINDOW_S,
            "lastRestartReason": self._last_restart_reason,
            "lastRestartAtUtc": self._last_restart_at,
            "tabs": {tid: {"lastRecoveredAtUtc": self._tab_last_recovered_at.get(tid)} for tid in self._tab_last_seen},
        }


supervisor = Supervisor()
app = FastAPI()


@app.middleware("http")
async def _reject_cross_origin_browser_requests(request: Request, call_next):
    """127.0.0.1-only blocks a remote attacker, not a malicious web page --
    see origin_guard.py's own doc comment. /stop and /restart in particular
    are a real local-DoS surface for any site the user happens to have
    open, with no auth of any kind otherwise."""
    if is_cross_origin_browser_request(request.headers.get("origin"), SUPERVISOR_PORT):
        log_event("supervisor", "rejected_cross_origin", origin=request.headers.get("origin"), path=request.url.path)
        return JSONResponse({"ok": False, "error": "Cross-origin requests are not allowed."}, status_code=403)
    if is_foreign_host(request.headers.get("host")):
        log_event("supervisor", "rejected_foreign_host", host=request.headers.get("host"), path=request.url.path)
        return JSONResponse({"ok": False, "error": "Requests must address 127.0.0.1 or localhost."}, status_code=403)
    return await call_next(request)


@app.on_event("startup")
async def _on_startup() -> None:
    log_event("supervisor", "listening", port=SUPERVISOR_PORT, backend_port=BACKEND_PORT, root=str(_ROOT_DIR))
    await supervisor.start()
    asyncio.create_task(supervisor.poll_loop())


@app.on_event("shutdown")
async def _on_shutdown() -> None:
    log_event("supervisor", "shutting_down")
    supervisor.stop(why="supervisor shutdown")


@app.get("/status")
async def get_status() -> JSONResponse:
    began = time.monotonic()
    if supervisor.is_running() and not supervisor._backend_answered:
        supervisor.look_in_background()
    body = JSONResponse(supervisor.status())
    took = time.monotonic() - began
    if took > SLOW_STATUS_S:
        log_event("supervisor", "status_slow", took_s=round(took, 2))
    return body


@app.post("/start")
async def post_start() -> JSONResponse:
    if supervisor.is_running():
        return JSONResponse({"ok": True, "alreadyRunning": True})
    started = await supervisor.start()
    return JSONResponse({"ok": started})


@app.post("/stop")
async def post_stop(request: Request) -> JSONResponse:
    client = request.client
    supervisor.stop(why=f"/stop from {client.host}:{client.port} ({request.headers.get('user-agent', '')})" if client else "/stop")
    return JSONResponse({"ok": True})


@app.post("/restart")
async def post_restart() -> JSONResponse:
    ok = await supervisor.restart("manual (HTTP /restart)")
    return JSONResponse({"ok": ok, "gaveUp": supervisor.status()["gaveUp"]})


if __name__ == "__main__":
    if sys.platform == "darwin":
        from app.parent_watch import end_with_parent

        end_with_parent()
    elif sys.platform != "win32":
        _set_parent_death_signal()
    from app import quiet_access_log

    quiet_access_log.install()   # the shell's /status polls that answered fine are not logged
    uvicorn.run(app, host="127.0.0.1", port=SUPERVISOR_PORT)
