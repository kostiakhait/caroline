"""Closes a chain's headless session once it has nothing left to do.

The channel opens one ChatSession per Agent Bus chainId, and each holds its own engine process (a Claude CLI, some
200 MB). Kept for the process lifetime they filled the server (2026-12-14, live: 14 processes and 3.3 GB in the room
secretary after eight requests). A closed chain loses nothing: its session id is on disk, so a later message of the same
chain starts a session that continues the same conversation."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from app.logging_setup import log_event
from app.operations import REGISTRY

IDLE_S = float(os.environ.get("AKINAKES_SESSION_IDLE_S") or 60)


def _busy(session: Any) -> bool:
    return bool(session.turn_pending or session.queue or REGISTRY.running_for_tab(session.tab_id))


async def close_when_idle(sessions: dict[str, Any], session: Any, idle_s: float = IDLE_S) -> None:
    """Waits until the session has been idle for idle_s after a turn, then ends it and its engine process."""
    while True:
        await asyncio.sleep(idle_s)
        if session.ended or sessions.get(session.tab_id) is not session:
            return
        if not _busy(session):
            break
    await close(sessions, session)


async def close(sessions: dict[str, Any], session: Any) -> None:
    """Ends the session, its retry timers and its engine process."""
    del sessions[session.tab_id]
    client, session.client = session.client, None  # disconnected below, not interrupted by dispose()
    session.dispose()
    if client is not None:
        await session._safe_disconnect(client)  # noqa: SLF001 -- ends the engine process
    log_event("plugin:akinakes-channel", "idle_session_closed", tab_id=session.tab_id)
