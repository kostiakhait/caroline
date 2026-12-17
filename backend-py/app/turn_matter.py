"""Which matter (track) a turn belongs to, for the turns the router never sees (2026-12-01).

A real message of the owner is routed by turn.track.route (app/memory_advisor.py). Everything else that becomes a turn
-- a report on an incoming message, a digest, a reminder, a completion check -- belongs to a matter of its own, named
here by code from the note itself, so that what Caroline says in such a turn is never mistaken for part of the owner's
task (2026-12-01: a report on an incoming Telegram message ended with an offer, and the owner's "Делай" about his own
task was taken as the answer to it)."""

from __future__ import annotations

import re

INCOMING = "incoming:"
INTERNAL = "internal:"

_HEAD_END = re.compile(r" \((?:sender|chat_id|message_id|id)\b| -- |:\s*$")


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()[:160]


def of_internal(text: str) -> tuple[str, str]:
    """(track key, matter words) of a turn that is not a message of the owner."""
    body = (text or "").replace("⁣[[caroline-internal-turn]]⁣", "").strip()
    first = body.split("\n", 1)[0].strip()
    if first.startswith("[A digest of messages"):
        return INCOMING + "digest", "a digest of incoming messages"
    if first.startswith("[New "):
        head = _HEAD_END.split(first[1:], 1)[0].strip().rstrip("]").strip()
        return INCOMING + _key(head), head[:160]
    words = re.sub(r"^[\W_]+", "", first)[:100].strip() or "background work"
    return INTERNAL + _key(words)[:60], words
