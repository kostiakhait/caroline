"""«Log in to Claude» opens ONE sign-in page (the owner, 2026-12-31: two identical pages opened): the CLI opens its own
automatic link; the manual link it prints is shown to the user, never opened by the backend too."""
import asyncio
import sys
import webbrowser

from app import cli_control

CLI_OUT = ("Opening browser to sign in\u2026\n"
           "If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?code=true&redirect_uri=x&state=s\n")


def test_printed_link_is_streamed_not_opened(monkeypatch):
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url) or True)
    monkeypatch.setattr(cli_control, "resolve_claude_exe", lambda: sys.executable)
    real_exec = asyncio.create_subprocess_exec

    async def fake_exec(_exe, *_args, **kw):  # the CLI: prints what `claude auth login --claudeai` prints, exits 0
        return await real_exec(sys.executable, "-c", f"import sys; sys.stdout.write({CLI_OUT!r})", **kw)

    monkeypatch.setattr(cli_control.asyncio, "create_subprocess_exec", fake_exec)
    chunks = []

    async def on_chunk(_name, text):
        chunks.append(text)

    ok = asyncio.run(cli_control.spawn_auth_login(".", on_chunk))
    assert ok
    assert opened == []
    assert "If the browser didn't open, visit: https://claude.com/" in "".join(chunks)
