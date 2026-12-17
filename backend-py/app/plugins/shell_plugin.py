"""shell -- generic command/Python execution (2026-09-13), added alongside
files_plugin.py's read_file/write_file for the same reason: the small-model
primary path (small_model_engine.py) only ever sees tools collected via
discover_plugins(), and unlike the full Claude Agent SDK path it has no
built-in Bash of its own. Without this, any task needing to run a script or
shell command (editing a .pptx with python-pptx, checking something with a
one-off command, etc.) was silently impossible on that path rather than
escalating to the full SDK -- confirmed live as a real capability gap
(2026-09-13).
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from app.process_kill import kill_process_tree
from app.plugins.loader import Plugin, PluginTool

# See screenshot_plugin.py's identical constant/comment -- this backend runs
# under pythonw.exe (no console of its own), so without this every spawned
# child flashes/holds open an auto-allocated console window.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_TIMEOUT_S = 120
MAX_OUTPUT_CHARS = 50_000


def _format_output(stdout: bytes, stderr: bytes, returncode: int) -> str:
    out = stdout.decode("utf-8", errors="replace")
    err = stderr.decode("utf-8", errors="replace")
    parts = [f"exit code: {returncode}"]
    if out:
        parts.append(f"stdout:\n{out}")
    if err:
        parts.append(f"stderr:\n{err}")
    text = "\n\n".join(parts)
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + f"\n\n[... truncated, {len(text)} characters total ...]"
    return text


async def _run(proc_coro: Any, timeout_s: float) -> str:
    proc = await proc_coro
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        # The whole tree, not proc.kill(): for run_command `proc` is only the
        # shell, and killing the shell alone leaves the command it launched running.
        kill_process_tree(proc.pid, why="command timed out")
        await proc.communicate()
        raise TimeoutError(f"Command timed out after {timeout_s}s and was killed.") from None
    except asyncio.CancelledError:
        # Bug fix (2026-10-09): Stop cancels this tool call's task, and that
        # used to be ALL it did -- the command itself kept running to the end,
        # which is exactly what Stop exists to prevent.
        kill_process_tree(proc.pid, why="tool call cancelled (Stop)")
        raise
    return _format_output(stdout, stderr, proc.returncode)


def _missing_cwd(cwd: str | None) -> dict[str, Any] | None:
    """A clear error for a working directory that does not exist (2026-10-23). The bare
    FileNotFoundError that subprocess raised read like a problem in the script -- on the sw test
    box a correct run_python was retried as if its code were wrong, because the model had passed
    a cwd of its own invention."""
    if cwd and not Path(cwd).is_dir():
        return {"text": f"The working directory {cwd!r} does not exist -- leave cwd out, or give one that does. "
                        "Nothing was run.", "is_error": True}
    return None


async def run_command(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    command = args["command"]
    cwd = args.get("cwd") or None
    missing = _missing_cwd(cwd)
    if missing:
        return missing
    timeout_s = args.get("timeout_s") or DEFAULT_TIMEOUT_S
    proc_coro = asyncio.create_subprocess_shell(
        command, cwd=cwd,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=_NO_WINDOW,
    )
    text = await _run(proc_coro, timeout_s)
    return {"text": text}


async def run_python(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    code = args["code"]
    cwd = args.get("cwd") or None
    missing = _missing_cwd(cwd)
    if missing:
        return missing
    timeout_s = args.get("timeout_s") or DEFAULT_TIMEOUT_S
    # Written to a temp file rather than passed via `python -c` -- multi-line
    # scripts with embedded quotes are common (e.g. python-pptx edits) and
    # shell-escaping those through -c is exactly the kind of thing that goes
    # subtly wrong; a real file sidesteps it entirely.
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(code)
        script_path = f.name
    try:
        proc_coro = asyncio.create_subprocess_exec(
            sys.executable, script_path, cwd=cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
        text = await _run(proc_coro, timeout_s)
    finally:
        Path(script_path).unlink(missing_ok=True)
    return {"text": text}


def _usage_instructions() -> str:
    # Platform-branched 2026-10-21 (Linux parity pass, messenger-integrations
    # testing plan): this used to be hardcoded Windows text (tasklist/
    # taskkill) unconditionally, which would actively mislead the model into
    # issuing Windows-only commands on a Linux tab -- same reasoning
    # files_plugin.py's own Linux port note (2026-10-05) already applied to
    # that plugin's instructions.
    if sys.platform == "win32":
        return (
            "Before telling the user a process/application has stopped or isn't running, don't conclude that from "
            "a single exact-name check (`tasklist /FI \"IMAGENAME eq foo.exe\"`, `taskkill /IM foo.exe`) alone. Many "
            "Windows applications run as a thin launcher that exits almost immediately after spawning the real "
            "worker process under a DIFFERENT name -- the process you started is not necessarily the one that keeps "
            "running, so a negative result from an exact-name filter only means that one name isn't running right "
            "now, not that the application itself has stopped. Before reporting it stopped, run a broader check "
            "first -- a plain `tasklist` (or `tasklist | findstr <partial-name>`) and actually look at the full "
            "list for anything plausibly related, not just the one name you expected. If the application has its "
            "own status mechanism (a CLI like `adb`, a PID/lock file, a management API), prefer that over guessing "
            "at a Windows process name."
        )
    return (
        "Before telling the user a process/application has stopped or isn't running, don't conclude that from "
        "a single exact-name check (`pgrep -x foo`, `pkill foo`) alone. Many applications run as a thin launcher "
        "that exits almost immediately after spawning the real worker process under a DIFFERENT name -- the "
        "process you started is not necessarily the one that keeps running, so a negative result from an "
        "exact-name filter only means that one name isn't running right now, not that the application itself has "
        "stopped. Before reporting it stopped, run a broader check first -- a plain `ps aux` (or `ps aux | grep "
        "<partial-name>`) and actually look at the full list for anything plausibly related, not just the one "
        "name you expected. If the application has its own status mechanism (a CLI like `adb`, a PID/lock file, "
        "a management API), prefer that over guessing at a process name."
    )


_SHELL_KIND = "Windows shell" if sys.platform == "win32" else "macOS shell" if sys.platform == "darwin" else "shell"

PLUGIN = Plugin(
    name="shell",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "run_command",
            f"Run a {_SHELL_KIND} command and return its exit code, stdout, and stderr. Use this for anything a "
            "human would run in a terminal -- inspecting/moving files, calling a CLI tool, etc. Defaults to a "
            f"{DEFAULT_TIMEOUT_S}s timeout (override with timeout_s); the process is killed if it exceeds it.",
            {"command": str, "cwd": str | None, "timeout_s": int | None}, run_command,
        ),
        PluginTool(
            "run_python",
            "Run a Python script (arbitrary multi-line code, using this machine's own Python environment) and "
            "return its exit code, stdout, and stderr. Use this for anything that needs real logic rather than "
            "a one-line shell command -- processing data, building or editing documents, and so on. Documents "
            "are made with the installed libraries, never by assembling a file format's XML or bytes by hand "
            "(that breaks): Word (.docx) with python-docx, Excel (.xlsx) with openpyxl or XlsxWriter, "
            "PowerPoint (.pptx) with python-pptx, PDF with reportlab. Write the file to the exact path the task "
            f"gives, not a temporary one. Defaults to a {DEFAULT_TIMEOUT_S}s timeout (override with timeout_s).",
            {"code": str, "cwd": str | None, "timeout_s": int | None}, run_python,
        ),
    ],
)
