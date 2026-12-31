"""Reports what blocks the backend's event loop, and for how long.

Found 2026-10-10: the loop regularly stood still for 10-15 s at a time, and
every network call made from it (memory, Notes, the SW balance) collected
several such stalls -- 30 to 90 s for a request the server answers in under
one. The log showed the gaps but not their cause. This watchdog runs in a
thread of its own: it pings the loop every PING_INTERVAL_S, and when a ping
has gone unanswered for longer than STALL_THRESHOLD_S it logs the stack of
the loop's thread -- the code that holds it -- and again every
RESAMPLE_EVERY_S while the stall lasts; when the loop answers again it logs
how long the stall was.

2026-12-30 (plan 1d, owner: "the backend's dispatcher must have the higher priority"): the same thread answers the
supervisor's health question on a port of its own (GET /health: pid, how long the loop has been silent), so a busy loop
is never taken for a dead backend; the thread runs at the highest thread priority on Windows. A stall record also says
how loaded the machine was: processor, memory, disk and the processes that took the most processor.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.logging_setup import log_event

PING_INTERVAL_S = 0.5
STALL_THRESHOLD_S = 2.0
RESAMPLE_EVERY_S = 5.0
MAX_STACK_CHARS = 6000
TOP_PROCESSES = 6
LOAD_SAMPLE_S = 0.5

_started = False


def start(loop: asyncio.AbstractEventLoop) -> None:
    """Starts the watchdog for `loop`; call from inside the loop's thread."""
    global _started
    if _started:
        return
    _started = True
    loop_thread_id = threading.get_ident()
    threading.Thread(target=_watch, args=(loop, loop_thread_id), name="loop-watchdog", daemon=True).start()
    log_event("engine", "loop_watchdog_started", threshold_s=STALL_THRESHOLD_S)
    _start_health()


# The time the loop last answered a ping (monotonic); read by the health thread.
_answered = [time.monotonic()]
_born = time.monotonic()


def _raise_thread_priority() -> None:
    """The calling thread to the highest priority (Windows); elsewhere a thread cannot be raised without root."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), 2)  # THREAD_PRIORITY_HIGHEST
    except Exception:  # noqa: BLE001 -- priority is a help, never a condition
        pass


class _Health(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 -- the stdlib's name
        if self.path != "/health":
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps({
            "pid": os.getpid(),
            "loopSilentS": round(time.monotonic() - _answered[0], 1),
            "uptimeS": round(time.monotonic() - _born, 1),
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- the stdlib's name
        pass


def _start_health() -> int | None:
    """Listens on a free loopback port in a thread of its own and announces it (event health_listening) for the supervisor."""
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Health)
    except OSError as exc:
        log_event("engine", "health_listen_failed", error=f"{type(exc).__name__}: {exc!r}")
        return None
    server.daemon_threads = True
    port = server.server_address[1]

    def serve() -> None:
        _raise_thread_priority()
        server.serve_forever(poll_interval=0.5)

    threading.Thread(target=serve, name="health", daemon=True).start()
    log_event("engine", "health_listening", port=port, pid=os.getpid())
    return port


def machine_load() -> dict:
    """How loaded the machine is now: processor and memory, disk activity and the processes taking the most processor.
    Sampled over LOAD_SAMPLE_S in the calling thread (never the loop's)."""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return {}
    out: dict = {}
    try:
        procs = []
        for p in psutil.process_iter(["pid", "name"]):
            try:
                p.cpu_percent(None)
                procs.append(p)
            except Exception:  # noqa: BLE001
                pass
        disk0 = psutil.disk_io_counters()
        psutil.cpu_percent(None)
        time.sleep(LOAD_SAMPLE_S)
        out["cpuPercent"] = psutil.cpu_percent(None)
        vm = psutil.virtual_memory()
        out["memAvailableMB"] = vm.available // (1 << 20)
        out["memPercent"] = vm.percent
        disk1 = psutil.disk_io_counters()
        if disk0 and disk1:
            ms = (disk1.read_time - disk0.read_time) + (disk1.write_time - disk0.write_time)
            out["diskBusyPercent"] = round(min(100.0, ms / (LOAD_SAMPLE_S * 10)), 1)
            out["diskMBps"] = round(((disk1.read_bytes - disk0.read_bytes) + (disk1.write_bytes - disk0.write_bytes)) / LOAD_SAMPLE_S / (1 << 20), 1)
        top = []
        for p in procs:
            try:
                top.append((p.cpu_percent(None), p.info["name"], p.info["pid"]))
            except Exception:  # noqa: BLE001
                pass
        top.sort(reverse=True)
        out["top"] = [f"{name} {pid}: {cpu:.0f}%" for cpu, name, pid in top[:TOP_PROCESSES]]
    except Exception as exc:  # noqa: BLE001 -- a diagnostic must never take anything down
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _stack_of(thread_id: int) -> str:
    frame = sys._current_frames().get(thread_id)
    if frame is None:
        return "(no frame)"
    text = "".join(traceback.format_stack(frame))
    return text[-MAX_STACK_CHARS:]


def _watch(loop: asyncio.AbstractEventLoop, loop_thread_id: int) -> None:
    answered = _answered
    answered[0] = time.monotonic()

    def pong() -> None:
        answered[0] = time.monotonic()

    stalled_since: float | None = None
    last_sample = 0.0
    while not loop.is_closed():
        try:
            loop.call_soon_threadsafe(pong)
        except RuntimeError:
            return  # the loop is closed
        time.sleep(PING_INTERVAL_S)
        now = time.monotonic()
        silent = now - answered[0]
        if silent > STALL_THRESHOLD_S:
            if stalled_since is None:
                stalled_since = answered[0]
                last_sample = 0.0
            if now - last_sample >= RESAMPLE_EVERY_S:
                last_sample = now
                try:
                    stack = _stack_of(loop_thread_id)
                    log_event("engine", "event_loop_blocked", blocked_s=round(silent, 1), stack=stack, load=machine_load())
                except Exception:  # noqa: BLE001 -- a diagnostic must never take anything down
                    pass
        elif stalled_since is not None:
            try:
                log_event("engine", "event_loop_unblocked", blocked_s=round(answered[0] - stalled_since, 1))
            except Exception:  # noqa: BLE001
                pass
            stalled_since = None
