"""People taking part in the work of a bureau (owner, 2026-12-03: "people PARTICIPATE in solving it"; 2026-12-06: the
secretary answers at once and the work goes on between turns).

A level secretary that needs something from people puts the question in the room (akinakes_channel.level_ask_people) and
ends its turn. The question is kept here, in a file that survives a restart. A check by the clock reads the room: when
the people asked have answered (or when the reminders have run out) the secretary gets a new turn with their words; when
they are silent for the reminder interval, one reminder is posted in the room. Nothing here reads what people wrote.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from uuid import uuid4

from app.logging_setup import log_event

REMIND_AFTER_S = 4 * 3600      # a person's time scale: the first reminder after four hours
MAX_REMINDERS = 3              # then the secretary goes on with what it has
CHECK_EVERY_S = 60


def state_path() -> Path:
    base = os.environ.get("AKINAKES_STATE_DIR") or "/workspace/akinakes_state"
    return Path(base) / "people_asks.json"


def _load() -> list[dict[str, Any]]:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [a for a in data if isinstance(a, dict)] if isinstance(data, list) else []


def _save(asks: list[dict[str, Any]]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asks, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def add(ask: dict[str, Any], remind_after_s: float | None = None) -> dict[str, Any]:
    now = time.time()
    record = {**ask, "id": uuid4().hex[:12], "asked_at": now, "last_event_at": now, "reminders": 0,
              "remind_after_s": float(remind_after_s or REMIND_AFTER_S), "status": "open"}
    _save(_load() + [record])
    log_event("plugin:akinakes-people", "ask_recorded", ask_id=record["id"], room_id=record.get("room_id"), uids=record.get("uids"))
    return record


def open_asks() -> list[dict[str, Any]]:
    return [a for a in _load() if a.get("status") == "open"]


def update(ask_id: str, **changes: Any) -> None:
    asks = _load()
    for a in asks:
        if a.get("id") == ask_id:
            a.update(changes)
    _save(asks)


def answers_of(ask: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, list[str]]:
    """What each asked person wrote in the room since the question, by uid."""
    got: dict[str, list[str]] = {}
    for m in messages:
        uid = m.get("sender_uid")
        if uid in (ask.get("uids") or []):
            text = (m.get("payload") or {}).get("text") or m.get("text")
            if text:
                got.setdefault(uid, []).append(str(text))
    return got


def reminder_text(ask: dict[str, Any], missing: list[str]) -> str:
    return (f'Reminder ({ask["reminders"] + 1} of {MAX_REMINDERS}): {", ".join(missing)} -- still waiting for your answer to:\n'
            f'{ask.get("text", "")}')


async def check(read_room: Callable[[str, int], Awaitable[list[dict[str, Any]]]],
                post: Callable[[str, str], Awaitable[int]],
                resume: Callable[[dict[str, Any], dict[str, list[str]], list[str]], Awaitable[None]],
                now: float | None = None) -> None:
    """One pass over the open questions. read_room(room_id, after_seq) -> messages; post(room_id, text) -> seq;
    resume(ask, answers, missing) starts the secretary's new turn."""
    now = now if now is not None else time.time()
    for ask in open_asks():
        try:
            answers = answers_of(ask, await read_room(ask["room_id"], int(ask.get("seq") or 0)))
            missing = [u for u in ask.get("uids") or [] if u not in answers]
            exhausted = ask["reminders"] >= MAX_REMINDERS and now - ask["last_event_at"] >= ask["remind_after_s"]
            if not missing or exhausted:
                update(ask["id"], status="answered" if not missing else "expired")
                await resume(ask, answers, missing)
            elif now - ask["last_event_at"] >= ask["remind_after_s"]:
                await post(ask["room_id"], reminder_text(ask, missing))
                update(ask["id"], reminders=ask["reminders"] + 1, last_event_at=now)
        except Exception as exc:  # noqa: BLE001 -- the next pass tries again
            log_event("plugin:akinakes-people", "check_failed", ask_id=ask.get("id"), error=str(exc)[:200])
