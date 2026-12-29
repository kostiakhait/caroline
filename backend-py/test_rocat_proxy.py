"""In RoCat she goes out the browser's way: through rocatd's proxy (CAROLINE_ROCAT_PROXY). Her Chromium is given it, and
Telegram's stream goes through a CONNECT tunnel of it; without RoCat nothing changes."""

import asyncio
import base64

import pytest

from app import rocat_proxy, telegram_channel


async def _fake_proxy(seen: list[str]) -> asyncio.base_events.Server:
    """A CONNECT proxy that wants rocat-plain:tok and then echoes the stream back with a mark."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = []
        while (line := await reader.readline()) not in (b"\r\n", b""):
            head.append(line.decode().strip())
        seen.extend(head)
        good = "Proxy-Authorization: Basic " + base64.b64encode(b"rocat-plain:tok").decode()
        if good not in head:
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        data = await reader.readexactly(4)
        writer.write(b"via:" + data)
        await writer.drain()
        writer.close()

    return await asyncio.start_server(serve, "127.0.0.1", 0)


def test_a_stream_goes_through_the_proxy_with_its_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        seen: list[str] = []
        server = await _fake_proxy(seen)
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("CAROLINE_ROCAT_PROXY", f"http://rocat-plain:tok@127.0.0.1:{port}")
        reader, writer = await rocat_proxy.open_tunnel("149.154.167.51", 443, 5)
        writer.write(b"ping")
        await writer.drain()
        assert await reader.readexactly(8) == b"via:ping"
        writer.close()
        assert seen[0] == "CONNECT 149.154.167.51:443 HTTP/1.1"
        monkeypatch.setenv("CAROLINE_ROCAT_PROXY", f"http://rocat-plain:wrong@127.0.0.1:{port}")
        with pytest.raises(ConnectionError):
            await rocat_proxy.open_tunnel("2001:b28:f23d:f001::a", 443, 5)
        assert "CONNECT [2001:b28:f23d:f001::a]:443 HTTP/1.1" in seen
        server.close()

    asyncio.run(run())


def test_her_chromium_gets_the_proxy_only_in_rocat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CAROLINE_ROCAT_PROXY", raising=False)
    assert rocat_proxy.playwright_proxy() is None
    monkeypatch.setenv("CAROLINE_ROCAT_PROXY", "http://rocat-plain:t%40k@127.0.0.1:5555")
    p = rocat_proxy.playwright_proxy()
    assert p == {"server": "http://127.0.0.1:5555", "username": "rocat-plain", "password": "t@k", "bypass": rocat_proxy.LOCAL}


def test_telegram_connects_through_rocat_only_in_rocat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram_channel, "TELEGRAM_API_ID", 1)
    monkeypatch.setattr(telegram_channel, "TELEGRAM_API_HASH", "x")
    monkeypatch.delenv("CAROLINE_ROCAT_PROXY", raising=False)
    assert telegram_channel._new_client()._connection is not telegram_channel._ThroughRoCat  # noqa: SLF001
    monkeypatch.setenv("CAROLINE_ROCAT_PROXY", "http://rocat-plain:tok@127.0.0.1:5555")
    assert telegram_channel._new_client()._connection is telegram_channel._ThroughRoCat  # noqa: SLF001
