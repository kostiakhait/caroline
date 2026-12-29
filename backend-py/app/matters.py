"""What she cares about for the owner, and how sure she is of it (owner's orders 2026-12-27).

«Кэролайн вообще не должна заботиться вопросами, которые не важны для пользователя... Если у нее нет оснований считать
вопрос важным, она должна однократно спросить, важен ли он для пользователя, при явном нет - снять с рассмотрения. Если
вопрос не отвечен - сама может назначить дату.»
«Она должна брать неподтвержденные пользователем даты, как предположительные и периодически (но не чаще раза в день)
запрашивать их подтверждения. Для дат ближе трех дней - не чаще раза в два часа.» -- «Все даты, которые не подтвердил
пользователь».

A matter is a record of her schedule (app/plugins/scheduler_plugin.py) or an event of the owner's calendar
(app/user_calendar.py). Each carries, set when it is kept (matter.check, app/microagents/matter_check.py):
  importance        "grounded" (she has grounds), "unasked" (no grounds: to be asked once), "asked", "yes" (he said so);
                    missing or "unchecked": not judged yet
  importanceAskedAt when she asked
  dateKind          "matter" (a date of the thing itself) or "wakeup" (only when she comes back to her own work)
  dateConfirmed     the owner named or confirmed it; a wakeup needs no confirmation
  dateSource        where an unconfirmed date came from
  dateAskedAt       when she last asked him to confirm it
What the owner dismissed ("not important") is dropped and remembered in <workspace>/matters.json, so the same matter is
not taken up again. The questions are put to him by code (questions_note), all due ones in one message."""

from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app import dialogue_log
from app.logging_setup import log_event

# The owner's cadence for confirming a date (2026-12-27): once a day at most, every two hours at most when it is near.
DATE_ASK_EVERY_S = 24 * 3600
NEAR_DATE_ASK_EVERY_S = 2 * 3600
NEAR_DATE = timedelta(days=3)
DISMISSED_KEPT = 200

GROUNDED, UNASKED, ASKED, YES, UNCHECKED = "grounded", "unasked", "asked", "yes", "unchecked"
CARED = (GROUNDED, YES)

_lock = threading.Lock()


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "matters.json"


def _load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    from app import state_sync

    state_sync.changed(workspace_dir, "matters")


def dismissed(workspace_dir: str) -> list[str]:
    return [str(d.get("text") or "") for d in _load(workspace_dir).get("dismissed") or []]


def dismiss(workspace_dir: str, text: str) -> None:
    with _lock:
        data = _load(workspace_dir)
        items = list(data.get("dismissed") or [])
        items.append({"text": text[:300], "at": time.time()})
        data["dismissed"] = items[-DISMISSED_KEPT:]
        _save(workspace_dir, data)


def owner_dialogue(workspace_dir: str, tab_id: str | None, at_ms: float | None = None) -> str:
    """The owner's dialogue in that tab, as the window showed it: the last day, or, for a matter written down earlier
    (`at_ms`, when it was written), the day before it was written -- what he said then is what it came from."""
    try:
        entries = dialogue_log.read_entries(workspace_dir, tab_id or "1")
        if at_ms:
            window = dialogue_log.OWNER_DIALOGUE_WINDOW_MINUTES * 60 * 1000
            entries = [e for e in entries if at_ms - window <= float(e.get("ms") or 0) <= at_ms]
            picked = dialogue_log.select(entries, limit=dialogue_log.MAX_LIMIT, include_withheld=False)
        else:
            picked = dialogue_log.select(entries, limit=dialogue_log.MAX_LIMIT,
                                         since_minutes=dialogue_log.OWNER_DIALOGUE_WINDOW_MINUTES, include_withheld=False)
    except Exception as exc:  # noqa: BLE001 -- judged without it
        log_event("engine", "matter_dialogue_failed", tab_id=tab_id, error=str(exc)[:200])
        return ""
    return dialogue_log.render(picked) if picked else ""


async def check(workspace_dir: str, note: str, when: str, source: str, tab_id: str | None,
                written_at: str | None = None) -> dict[str, Any] | None:
    """matter.check on one matter; None when the check could not be made. `written_at`: when a matter written down
    earlier was written (ISO), so that it is judged against what was said then."""
    from app.microagents.matter_check import MATTER_CHECK
    from app.plugins.voice_api import _run_local_microagent  # local: voice_api imports the plugin loader

    at = _moment(written_at) if written_at else None
    dialogue = owner_dialogue(workspace_dir, tab_id, at.timestamp() * 1000 if at else None)
    agent_input = {"note": note, "when": when or "", "source": source, "dialogue": dialogue,
                   "dismissed": dismissed(workspace_dir)}
    try:
        result = await _run_local_microagent(MATTER_CHECK, "app.microagents.matter_check", agent_input)
    except Exception as exc:  # noqa: BLE001 -- unchecked: judged again later
        log_event("engine", "matter_check_failed", error=str(exc)[:200], error_type=type(exc).__name__)
        return None
    if not result or result.get("status") != "ok":
        log_event("engine", "matter_check_failed", error=(result or {}).get("error"))
        return None
    output = result.get("output") or {}
    log_event("engine", "matter_check_done", grounds=output.get("grounds"), date_kind=output.get("date_kind"),
              date_by_owner=output.get("date_by_owner"), dismissed=output.get("dismissed"), why=output.get("why"))
    return output


def fields_of(checked: dict[str, Any] | None, source: str) -> dict[str, Any]:
    """The bookkeeping a matter is kept with. A failed check: "unchecked", judged again later."""
    if not checked:
        return {"importance": UNCHECKED}
    kind = checked.get("date_kind") if checked.get("date_kind") in ("matter", "wakeup") else "matter"
    confirmed = kind == "wakeup" or bool(checked.get("date_by_owner"))
    fields: dict[str, Any] = {"importance": GROUNDED if checked.get("grounds") else UNASKED, "dateKind": kind,
                              "dateConfirmed": confirmed}
    if not confirmed:
        fields["dateSource"] = source
    return fields


def owners_own(fields: dict[str, Any] | None = None) -> dict[str, Any]:
    """A matter the owner himself put in (his own calendar, the calendar page): cared for, its date his."""
    return {**(fields or {}), "importance": YES, "dateKind": "matter", "dateConfirmed": True}


def is_judged(record: dict[str, Any]) -> bool:
    return record.get("importance") in (GROUNDED, UNASKED, ASKED, YES)


# --- what to ask -------------------------------------------------------------------------------------------------------

def _moment(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"   # "...Z" (how createdAtIso is written) is not read by this Python's fromisoformat
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        try:
            moment = datetime.combine(date.fromisoformat(text[:10]), datetime.min.time())
        except (TypeError, ValueError):
            return None
    return moment if moment.tzinfo else moment.astimezone()


def to_ask(record: dict[str, Any], when: Any, now: datetime) -> dict[str, bool]:
    """{"importance": ask whether it matters, "date": ask to confirm its date} for one matter, now."""
    moment = _moment(when)
    ahead = moment is not None and moment > now
    importance = record.get("importance") == UNASKED and ahead
    date_due = False
    if ahead and record.get("dateKind") == "matter" and record.get("dateConfirmed") is False:
        every = NEAR_DATE_ASK_EVERY_S if moment - now <= NEAR_DATE else DATE_ASK_EVERY_S
        last = record.get("dateAskedAt")
        date_due = not isinstance(last, (int, float)) or now.timestamp() - float(last) >= every
    return {"importance": importance, "date": date_due}


def open_items(workspace_dir: str, now: datetime) -> list[dict[str, Any]]:
    """Every matter with a question due now: {"ref", "title", "when", "source", "importance", "date"}."""
    from app import user_calendar
    from app.plugins import scheduler_plugin

    from app import machine

    out = []
    for r in scheduler_plugin._load_reminders():
        if r.get("fired") or r.get("kind") == scheduler_plugin.BACKUP_KIND or not machine.is_mine(workspace_dir, r):
            continue   # asked by the machine it was made on (app/machine.py)
        ask = to_ask(r, r.get("dueAtIso"), now)
        if any(ask.values()):
            out.append({"ref": f"reminder:{r['id']}", "title": str(r.get("note") or ""), "when": r.get("dueAtIso"),
                        "source": r.get("dateSource") or "", **ask})
    for e in user_calendar.all_events(workspace_dir):
        if not machine.is_mine(workspace_dir, e):
            continue
        ask = to_ask(e, e.get("start"), now)
        if any(ask.values()):
            out.append({"ref": f"event:{e['id']}", "title": str(e.get("title") or ""), "when": e.get("start"),
                        "source": e.get("dateSource") or "", **ask})
    return out


def mark_asked(workspace_dir: str, items: list[dict[str, Any]], now: datetime) -> None:
    from app import user_calendar
    from app.plugins import scheduler_plugin

    stamp = now.timestamp()
    by_ref = {i["ref"]: i for i in items}
    reminders = scheduler_plugin._load_reminders()
    changed = False
    for r in reminders:
        item = by_ref.get(f"reminder:{r.get('id')}")
        if item:
            changed = True
            if item["importance"]:
                r.update(importance=ASKED, importanceAskedAt=stamp)
            if item["date"]:
                r["dateAskedAt"] = stamp
    if changed:
        scheduler_plugin._save_reminders(reminders)
    for ref, item in by_ref.items():
        if ref.startswith("event:"):
            values: dict[str, Any] = {}
            if item["importance"]:
                values.update(importance=ASKED, importanceAskedAt=stamp)
            if item["date"]:
                values["dateAskedAt"] = stamp
            user_calendar.mark(workspace_dir, ref.split(":", 1)[1], **values)


def questions_note(items: list[dict[str, Any]]) -> str:
    """Her instruction for one message that puts every due question to the owner."""
    lines = []
    for i in items:
        asks = []
        if i["importance"]:
            asks.append("whether it matters to him at all (asked once: a plain no drops it for good)")
        if i["date"]:
            asks.append("whether this date is right" + (f" (it comes from {i['source']})" if i["source"] else ""))
        lines.append(f"- [{i['ref']}] {i['title'][:300]} -- {i['when']}: ask {' and '.join(asks)}")
    return (
        "Ask the owner, in ONE short message in his language, about the matters below. For each, ask exactly what is "
        "listed and nothing else; name each matter plainly by what it is about and its date, never by the bracketed "
        "reference (that is yours, for matter_answer when he replies). Do no other work on them now.\n" + "\n".join(lines)
    )


# --- his answer --------------------------------------------------------------------------------------------------------

def answer(workspace_dir: str, ref: str, important: bool | None, date_right: bool | None, new_date: str | None) -> str:
    """What the owner answered about one matter. Returns what became of it."""
    from app import user_calendar
    from app.plugins import scheduler_plugin

    kind, _, rid = ref.partition(":")
    if kind == "reminder":
        reminders = scheduler_plugin._load_reminders()
        record = next((r for r in reminders if r.get("id") == rid and not r.get("fired")), None)
        if record is None:
            return f"No such matter: {ref}."
        if important is False:
            dismiss(workspace_dir, str(record.get("note") or ""))
            scheduler_plugin._drop_moved(rid)
            log_event("engine", "matter_dismissed", ref=ref)
            return "Dropped for good: the owner said it does not matter."
        if important:
            record["importance"] = YES
        if new_date:
            record["dueAtIso"] = _moment(new_date).isoformat() if _moment(new_date) else record["dueAtIso"]
            record["dateConfirmed"] = True
        elif date_right:
            record["dateConfirmed"] = True
        scheduler_plugin._save_reminders(reminders)
        log_event("engine", "matter_answered", ref=ref, important=important, date_right=date_right, new_date=new_date)
        return f"Kept: {record.get('note')} -- {record.get('dueAtIso')}."
    if kind == "event":
        event = user_calendar.get(workspace_dir, rid)
        if event is None:
            return f"No such matter: {ref}."
        if important is False:
            dismiss(workspace_dir, str(event.get("title") or ""))
            user_calendar.delete(workspace_dir, rid)
            log_event("engine", "matter_dismissed", ref=ref)
            return "Dropped for good: the owner said it does not matter."
        values: dict[str, Any] = {}
        if important:
            values["importance"] = YES
        if new_date:
            user_calendar.update(workspace_dir, rid, {"start": new_date})
            values["dateConfirmed"] = True
        elif date_right:
            values["dateConfirmed"] = True
        if values:
            user_calendar.mark(workspace_dir, rid, **values)
        log_event("engine", "matter_answered", ref=ref, important=important, date_right=date_right, new_date=new_date)
        event = user_calendar.get(workspace_dir, rid) or event
        return f"Kept: {event.get('title')} -- {event.get('start')}."
    return f"No such matter: {ref}."
