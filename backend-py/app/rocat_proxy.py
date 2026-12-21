"""The way out of RoCat's Caroline: rocatd's own proxy, whose routes (direct, tunnel, Wildcat, as the person set them in
the browser) carry everything the browser sends too. RoCat gives its address with credentials in CAROLINE_ROCAT_PROXY and
also as HTTP(S)_PROXY, which httpx, urllib, the OpenAI SDK, codex and node read by themselves. What reads no environment
is given the proxy here: her Chromium (Playwright's `proxy`), and Telegram (a CONNECT tunnel for its MTProto stream).
Without RoCat (a standalone Caroline) there is no such variable and everything goes straight out as before."""

from __future__ import annotations

import asyncio
import base64
import os
from typing import Any
from urllib.parse import unquote, urlsplit

# what is on this machine never goes through the proxy (rocatd sets the same list in NO_PROXY)
LOCAL = "127.0.0.1,localhost,::1,cat-space.local"


def proxy_url() -> str | None:
    return os.environ.get("CAROLINE_ROCAT_PROXY") or None


def playwright_proxy() -> dict[str, Any] | None:
    """Playwright's `proxy` option for a Chromium of hers; None without RoCat."""
    url = proxy_url()
    if not url:
        return None
    u = urlsplit(url)
    return {"server": f"http://{u.hostname}:{u.port}", "username": unquote(u.username or ""),
            "password": unquote(u.password or ""), "bypass": LOCAL}


async def open_tunnel(host: str, port: int, timeout: float | None = None) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A TCP stream to host:port through rocatd's proxy (HTTP CONNECT)."""
    url = proxy_url()
    if not url:
        raise ConnectionError("no RoCat proxy")
    u = urlsplit(url)
    reader, writer = await asyncio.wait_for(asyncio.open_connection(u.hostname, u.port), timeout)
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    cred = base64.b64encode(f"{unquote(u.username or '')}:{unquote(u.password or '')}".encode()).decode()
    try:
        writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\nProxy-Authorization: Basic {cred}\r\n\r\n".encode())
        await writer.drain()
        status = await asyncio.wait_for(reader.readline(), timeout)
        while (line := await asyncio.wait_for(reader.readline(), timeout)) not in (b"\r\n", b"\n", b""):
            pass
        parts = status.split()
        if len(parts) < 2 or parts[1] != b"200" or line == b"":
            raise ConnectionError(f"RoCat's proxy did not open {target}: {status.decode(errors='replace').strip()}")
    except BaseException:
        writer.close()
        raise
    return reader, writer
