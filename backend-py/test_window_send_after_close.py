"""A send into a window's closed socket detaches the window and does not fail the session (2026-12-29).
Run: python -m pytest test_window_send_after_close.py -q"""
import asyncio

import pytest
from fastapi import WebSocketDisconnect

from app import main


class _Socket:
    def __init__(self, error=None):
        self.error, self.sent = error, []

    async def send_json(self, event):
        if self.error is not None:
            raise self.error
        self.sent.append(event)


class _Session:
    tab_id = "4"
    window_detached = False


def _link(socket):
    link = main._WsLink(socket)
    link.session = _Session()
    return link


@pytest.mark.parametrize("error", [
    RuntimeError("Unexpected ASGI message 'websocket.send', after sending 'websocket.close'."),
    RuntimeError('Cannot call "send" once a close message has been sent.'),
    WebSocketDisconnect(1006),
])
def test_a_closed_window_socket_is_detached_and_the_event_dropped(error):
    socket = _Socket(error)
    link = _link(socket)
    asyncio.run(link.send({"type": "status"}))
    assert link.websocket is None and link.session.window_detached is True
    asyncio.run(link.send({"type": "status"}))          # no window: dropped, as before


def test_an_open_window_gets_the_event_and_another_error_goes_up():
    socket = _Socket()
    link = _link(socket)
    asyncio.run(link.send({"type": "status"}))
    assert socket.sent == [{"type": "status"}] and link.websocket is socket
    link = _link(_Socket(RuntimeError("something else")))
    with pytest.raises(RuntimeError):
        asyncio.run(link.send({"type": "status"}))
    assert link.websocket is not None
