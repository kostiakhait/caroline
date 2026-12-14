"""The role of Caroline in a product that hosts her for one job (opt-in).

A host that runs Caroline for one product -- today only the Ferret browser editor (ferret/tools/caroline-host) -- puts the text of her role in
a file and gives its path as CAROLINE_PRODUCT_ROLE_FILE. The text goes into every engine's system prompt (Claude, Codex, the SW small-model
engine) right after her identity, and replaces the "personal assistant / secretary" framing there. Nothing sets the variable on her other
platforms: there this module returns None and nothing changes."""

from __future__ import annotations

import os
from pathlib import Path

from app import tab_profile

ENV = "CAROLINE_PRODUCT_ROLE_FILE"


def turn_ceiling_applies(tab_id: str | None = None) -> bool:
    """The limits for one whole turn (15 minutes in Claude mode, chat_session_shared.HANG_ABSOLUTE_CEILING_MS; 30 minutes in SW mode,
    small_model_engine.ABSOLUTE_TURN_TIMEOUT_S). Not in the Ferret game constructor (CAROLINE_FERRET_EDITOR=1 or a constructor tab profile, and only there; owner's
    command 2026-11-27): making a game is one long turn, and the limit cut it -- the build she was waiting for was cancelled and she
    started over with an empty head. A call that stalls and a process that goes silent are still caught."""
    return not tab_profile.is_constructor(tab_id)


def fast_lane_applies(tab_id: str | None = None) -> bool:
    """The fast lane (small_model_engine.try_fast_answer: a model with no tools answers what needs none). Not in the Ferret game constructor
    (CAROLINE_FERRET_EDITOR=1 or a constructor tab profile, and only there; owner's decision 2026-12-02): there it is handed the whole product role, tools and all, and
    wrote its tool calls as text, then "done" -- a student was told of a build and a model that nothing had made. Every request there goes to
    the cascade, whose answer is checked against the tool calls that were really made."""
    return not tab_profile.is_constructor(tab_id)


def self_resume_applies(tab_id: str | None = None) -> bool:
    """Taking up a task again by herself: after a restart or reconnect (the unfinished turn, lost operations, a waiting retry) and by the
    timers armed on a usage or balance limit. Not in the Ferret game constructor (CAROLINE_FERRET_EDITOR=1 or a constructor tab profile, and only there; owner's
    command 2026-12-03): there every turn spends the person's money, so work goes on only when they ask."""
    return not tab_profile.is_constructor(tab_id)


def secretary_duties_apply(tab_id: str | None = None) -> bool:
    """Mail, messengers, calendar, reminders, the phone, the settings kept in Notes: the secretary's work and data. Never the Ferret
    programmer's (owner, 2026-12-14): she is an isolated entity; only the accounts, the server memory and the Notes are shared."""
    return not tab_profile.is_constructor(tab_id)


def role_text(tab_id: str | None = None) -> str | None:
    """A tab with a profile of its own (app/tab_profile.py) has its own role file; any other tab the process's CAROLINE_PRODUCT_ROLE_FILE."""
    path = tab_profile.role_file(tab_id)
    if not path:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def role_clause(tab_id: str | None = None) -> str | None:
    """For the engines whose identity text calls her a personal assistant/secretary: the product role, stated as overriding that."""
    text = role_text(tab_id)
    if not text:
        return None
    return ("YOUR ROLE IN THIS PRODUCT (it replaces \"personal assistant\" and \"personal secretary\" above: here you are not an assistant "
            "and not a secretary; keep your name and the grammatical gender above):\n" + text)
