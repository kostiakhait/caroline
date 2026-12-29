"""Caroline does not work without squirrelwisdom.com (the owner's requirement from the start, restated 2026-12-21).

On 2026-12-21 an airport filter cut squirrelwisdom.com off while her traffic went out directly: her memory, mail, the
microagents and the reply checker all failed, and the turns still ran on a bare model, answering blind ("no such tool",
"three mailboxes"). Now every client that talks to the server reports here what came of its request, and while the server
is out of reach no turn starts: chat_session's submit() queues them (the same queue as an exhausted provider balance), the
status bar says UNREACHABLE_TEXT, and the queue goes on as soon as any request to the server is answered again.

Out of reach = the request did not get through (DNS, connection, TLS, a timeout: httpx.TransportError) or the server's
gateway answered that it is down (sw_api.RETRY_HTTP_STATUSES without 429) after the clients' own retries. Any other answer,
an error of the application included, means the server is there.

Module state, read and written from the event loop and from the microagent threads alike: one reference assignment each."""

from __future__ import annotations

from app.logging_setup import log_event

UNREACHABLE_TEXT = "No access to the server"
GATEWAY_DOWN_STATUSES = frozenset({501, 502, 503})

_reason: str | None = None


def unreachable_reason() -> str | None:
    return _reason


def failed(what: str) -> None:
    global _reason
    if _reason is None:
        log_event("engine", "sw_unreachable", reason=what[:300])
    _reason = what[:300] or "no answer"


def answered() -> None:
    global _reason
    if _reason is not None:
        log_event("engine", "sw_reachable_again", was=_reason)
    _reason = None


def status(code: int) -> None:
    """A response came: the server's gateway saying it is down counts as out of reach, anything else as there."""
    if code in GATEWAY_DOWN_STATUSES:
        failed(f"HTTP {code}")
    else:
        answered()
