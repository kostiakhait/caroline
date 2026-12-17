"""Ports backend/src/control.ts -- thin wrappers around the bundled `claude`
CLI binary for Settings' auth (status/login/logout) and MCP (list/add/
remove) actions. A different, secondary code path from chat_session.py's
own query() transport (which the SDK resolves internally) -- these are
one-shot diagnostic/admin subprocess calls, not the main chat connection.
"""

from __future__ import annotations

import asyncio
import platform
import re
import shutil
import subprocess
import webbrowser
from pathlib import Path
from typing import Awaitable, Callable

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CliNotFoundError(Exception):
    pass


def _find_bundled_cli() -> str | None:
    try:
        import claude_agent_sdk
    except Exception:
        return None
    cli_name = "claude.exe" if platform.system() == "Windows" else "claude"
    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / cli_name
    return str(bundled) if bundled.exists() else None


def resolve_claude_exe() -> str:
    bundled = _find_bundled_cli()
    if bundled:
        return bundled
    which_hit = shutil.which("claude.exe") or shutil.which("claude")
    if which_hit:
        return which_hit
    home_local = Path.home() / ".local" / "bin" / "claude.exe"
    if home_local.exists():
        return str(home_local)
    raise CliNotFoundError("Claude Code CLI (claude.exe) not found -- bundled path, PATH, and ~/.local/bin all missed.")


async def _run(args: list[str], cwd: str, timeout_s: float | None = None) -> dict[str, object]:
    """timeout_s (added 2026-09-20): None keeps the old wait-forever behavior
    for the commands that are genuinely interactive/long. A command that's
    supposed to answer quickly (auth status) passes one, so a wedged CLI
    can't leave its caller -- and everything queued behind it -- waiting
    forever: the process is killed and asyncio.TimeoutError raised."""
    # Run in a worker thread, not with asyncio.create_subprocess_exec: on Windows that call makes CreateProcess on the
    # event loop's own thread, and the first launch of the 210 MB bundled claude.exe was seen (2026-10-25, a fresh
    # install) to take 73 seconds in it -- the whole backend, its port included, stood still that long. A thread
    # blocks only this call; subprocess.run kills the child itself when the timeout runs out.
    def run_blocking() -> dict[str, object]:
        try:
            done = subprocess.run(
                [resolve_claude_exe(), *args], cwd=cwd, capture_output=True, timeout=timeout_s, creationflags=_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            raise asyncio.TimeoutError() from exc
        return {
            "code": done.returncode,
            "stdout": done.stdout.decode("utf-8", errors="replace"),
            "stderr": done.stderr.decode("utf-8", errors="replace"),
        }

    return await asyncio.to_thread(run_blocking)


async def auth_status(cwd: str, timeout_s: float | None = None) -> dict[str, object]:
    return await _run(["auth", "status"], cwd, timeout_s)


async def auth_logout(cwd: str) -> dict[str, object]:
    return await _run(["auth", "logout"], cwd)


_URL_RE = re.compile(r"https?://[^\s\"'<>]+")


def open_web_url(url: str) -> bool:
    """Opens an http(s) link in the user's browser (the backend runs on the user's own machine). Anything
    else is refused: a caller must not be able to start other things through this."""
    if not isinstance(url, str) or not re.fullmatch(r"https?://[^\s\"'<>]+", url.strip()):
        return False
    try:
        return bool(webbrowser.open(url.strip()))
    except Exception:  # noqa: BLE001
        return False


async def spawn_auth_login(cwd: str, on_chunk: Callable[[str, str], Awaitable[None]]) -> bool:
    """Starts the bundled CLI's own browser-based OAuth flow (`claude auth
    login --claudeai`). The CLI opens the system browser itself; stdout/
    stderr are streamed line-by-line via on_chunk(stream_name, text) so the
    caller can forward them as control_stream events (the fallback URL if
    the browser doesn't open automatically shows up this way), then
    resolves to whether the process exited 0."""

    opened = False

    async def pump(stream: asyncio.StreamReader | None, name: str) -> None:
        nonlocal opened
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            text = chunk.decode("utf-8", errors="replace")
            if not opened:
                found = _URL_RE.search(text)
                if found:
                    # The CLI does not always manage to open the browser itself: open the sign-in link here.
                    opened = True
                    open_web_url(found.group(0))
            await on_chunk(name, text)

    proc = await asyncio.create_subprocess_exec(
        resolve_claude_exe(), "auth", "login", "--claudeai", cwd=cwd,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=_NO_WINDOW,
    )
    await asyncio.gather(pump(proc.stdout, "stdout"), pump(proc.stderr, "stderr"))
    code = await proc.wait()
    return code == 0


async def mcp_list(cwd: str) -> dict[str, object]:
    return await _run(["mcp", "list"], cwd)


async def mcp_add(cwd: str, name: str, command: str, args: list[str] | None = None, scope: str = "local") -> dict[str, object]:
    return await _run(["mcp", "add", "--scope", scope, name, "--", command, *(args or [])], cwd)


async def mcp_remove(cwd: str, name: str) -> dict[str, object]:
    return await _run(["mcp", "remove", name], cwd)
