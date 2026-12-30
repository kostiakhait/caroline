"""scheduler -- Caroline's OWN reminders and recurring tasks: her internal events (2026-12-09).

The owner's own events -- his appointments, what he asks to be reminded of -- live in his calendar
(app/user_calendar.py, tools owner_calendar_*). What is here is hers: her wake-ups, her checks, her routines. She
keeps them to herself: creating, changing or cancelling one is not told to the owner (what a firing finds out for him
is, as before).

The two are apart by code, not by her judgement (owner's order 2026-12-27: «Нужно разделить расписания. Жестко»). Every
record here carries `whose`, decided by reminder.whose (app/microagents/reminder_whose.py), never by her: "caroline" for
her own work. A reminder of the owner's (he is to be told of something of his) never stays here: schedule_reminder and
update_reminder put it into his calendar instead, and the records nobody has checked yet (older ones, a failed check) are
checked and moved by sort_out_schedule and do not fire until then. Only an owner's repeating reminder whose rhythm the
calendar cannot hold stays, as whose "owner", and its firing tells him.

A reminder is one record in workspace/schedule.json. A one-off reminder has no
`cron` field and is marked fired once delivered. A recurring one carries a
`cron` expression (6 fields: second minute hour day-of-month month day-of-week,
local time, Sunday = 0) and keeps the same record: after each delivery its
dueAtIso moves to the next matching time. Nothing is copied or re-created.

If the app was closed when a recurring time passed, it fires once on the next
check and then resumes at the next future match, without catching up.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from app import machine, state_sync
from app.event_memory import forget_event_by_reminder_id, remember_event
from app.logging_setup import log_event
from app.reminder_tombstones import mark_cancelled
from app.plugins.loader import Plugin, PluginTool
from app.policies import follow_explicit_parameters_instruction
from app.session_context import get_tab_id
from app.task_supervisor import supervise
from app.workspace_dir import WORKSPACE_DIR

BACKUP_KIND = "vault-backup-hourly"
# Per explicit instruction (2026-10-15), part of the per-tab pseudo-session
# rework (see app/pseudo_tab.py): every reminder now carries the real tab_id
# of whichever session scheduled it, so it fires back into THAT tab's own
# pseudo-session (main.py's _on_reminder_due), not a single shared one. A
# reminder predating this field, or one scheduled by code that calls this
# tool outside any real session's own turn, falls back to the primary tab --
# the same tab the old shared background session always bridged to.
_DEFAULT_TAB_ID = "1"

# Per explicit instruction (2026-10-07), after a real incident: a reminder-
# driven turn used to always both (a) get live progress-narrator chatter
# while it ran and (b) be told, unconditionally, to "tell the user
# proactively" when done -- correct for something the user actually cares
# about (a mailbox check), completely wrong for Caroline's own routine
# internal upkeep (a memory backup), which produced unwanted "syncing..."
# commentary about internal mechanics nobody asked to hear. This is a
# GENERAL capability of every reminder, not a special case for one of
# them: "service" never narrates and never reports back (silent unless
# something is actually broken); "user" never narrates either, but still
# reports the outcome when done -- see main.py's _on_reminder_due for
# where this actually changes behavior.
EVENT_TYPES = ("service", "user")
_FIELD_RANGES = (("second", 0, 59), ("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12), ("weekday", 0, 7))


_INTERNAL = " Internal bookkeeping: do not mention this to the owner."

# Whose a record is (see the module doc). Anything else ("unchecked", missing) waits for sort_out_schedule.
OWN = "caroline"
OWNER = "owner"


def is_sorted(reminder: dict[str, Any]) -> bool:
    """Whose it is is known, and whether it matters to the owner and how sure its date is (app/matters.py)."""
    from app import matters

    return reminder.get("kind") == BACKUP_KIND or (reminder.get("whose") in (OWN, OWNER) and matters.is_judged(reminder))


def _to_sort(reminder: dict[str, Any]) -> bool:
    """Still to fire (or to be resumed after a restart) and nobody knows yet whose it is."""
    return (not reminder.get("fired") or bool(reminder.get("awaitingRetry"))) and not is_sorted(reminder) \
        and machine.is_mine(str(WORKSPACE_DIR), reminder)      # sorted out by the machine it was made on (app/machine.py)


async def _whose(note: str, schedule: str) -> dict[str, Any] | None:
    """reminder.whose on a note: {"whose", "title", "why"}, or None when the check failed."""
    from app.plugins.voice_api import _run_local_microagent  # local: voice_api imports the plugin loader
    from app.microagents.reminder_whose import REMINDER_WHOSE

    try:
        result = await _run_local_microagent(REMINDER_WHOSE, "app.microagents.reminder_whose", {"note": note, "schedule": schedule})
    except Exception as exc:  # noqa: BLE001 -- unchecked: the record waits for the next check
        log_event("engine", "reminder_whose_failed", error=str(exc)[:200], error_type=type(exc).__name__)
        return None
    if not result or result.get("status") != "ok":
        log_event("engine", "reminder_whose_failed", error=(result or {}).get("error"))
        return None
    output = result.get("output") or {}
    log_event("engine", "reminder_whose_done", whose=output.get("whose"), why=output.get("why"))
    return output


_RRULE_DAYS = ("SU", "MO", "TU", "WE", "TH", "FR", "SA", "SU")


def cron_to_rrule(cron_text: str) -> str | None:
    """The calendar's recurrence for a cron at one fixed time of day: every day, some weekdays, a day of the month or of
    the year. None for anything else (several times a day, steps, ranges)."""
    fields = str(cron_text or "").split()
    if len(fields) != 6 or not all(f.isdigit() for f in fields[:3]):
        return None
    day, month, weekday = fields[3:]
    if day == "*" and month == "*" and weekday == "*":
        return "FREQ=DAILY"
    if day == "*" and month == "*" and all(w.isdigit() and int(w) <= 7 for w in weekday.split(",")):
        return "FREQ=WEEKLY;BYDAY=" + ",".join(dict.fromkeys(_RRULE_DAYS[int(w)] for w in weekday.split(",")))
    if day.isdigit() and month == "*" and weekday == "*":
        return f"FREQ=MONTHLY;BYMONTHDAY={int(day)}"
    if day.isdigit() and month.isdigit() and weekday == "*":
        return f"FREQ=YEARLY;BYMONTH={int(month)};BYMONTHDAY={int(day)}"
    return None


def _to_owner_calendar(reminder_id: str, note: str, due_iso: str, cron_text: str | None, title: str,
                       extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The owner's reminder as an event of his calendar, reminding him at its time. None when its rhythm does not fit."""
    from app import user_calendar

    fields: dict[str, Any] = {
        "title": title.strip() or note[:80], "start": due_iso, "description": note, "alarms": [0],
        "source": "reminder", "sourceRef": reminder_id, **(extra or {}),
    }
    if cron_text:
        rrule = cron_to_rrule(cron_text)
        if rrule is None:
            return None
        fields["rrule"] = rrule
    try:
        event, _created = user_calendar.add(WORKSPACE_DIR, fields)
    except (ValueError, TypeError) as exc:
        log_event("engine", "owner_reminder_to_calendar_failed", reminder_id=reminder_id, error=str(exc)[:200])
        return None
    log_event("engine", "owner_reminder_to_calendar", reminder_id=reminder_id, event_id=event.get("id"), rrule=fields.get("rrule"))
    return event


def _drop_moved(reminder_id: str) -> None:
    """Out of her schedule for good: the cloud copy must not bring it back (reminder_tombstones), nor her event memory."""
    reminders = _load_reminders()
    _save_reminders([r for r in reminders if r.get("id") != reminder_id])
    mark_cancelled(WORKSPACE_DIR, reminder_id)
    forget_event_by_reminder_id(WORKSPACE_DIR, reminder_id)


def _owner_moved_text(event: dict[str, Any]) -> str:
    return (f"Not in your schedule: this is the owner's own matter, and your schedule holds only your own tasks. It is in his "
            f"calendar now (id {event['id']}): {event.get('title')}, {event.get('start')}, with a reminder at that time -- "
            "the calendar reminds him.")


async def _formulate_note(note: str) -> tuple[str, str]:
    """memory.formulate on a note: (the note as a clear instruction, what is missing when it cannot be told). A failed
    run keeps the note as it is."""
    from app.instruction_capture import tool_meanings
    from app.microagents.memory_formulate import FORMULATE
    from app.plugins.voice_api import _run_local_microagent  # local: voice_api imports the plugin loader

    try:
        result = await _run_local_microagent(FORMULATE, "app.microagents.memory_formulate",
                                             {"kind": "note", "text": note, "tools": tool_meanings(note)})
    except Exception as exc:  # noqa: BLE001 -- the note is kept as written
        log_event("engine", "note_formulate_failed", error=str(exc)[:200], error_type=type(exc).__name__)
        return note, ""
    output = (result or {}).get("output") or {}
    if (result or {}).get("status") != "ok":
        log_event("engine", "note_formulate_failed", error=(result or {}).get("error"))
        return note, ""
    if output.get("status") == "unclear":
        return note, str(output.get("missing") or "what it means")
    text = str(output.get("text") or "").strip() or note
    log_event("engine", "note_formulated", before=note[:300], after=text[:300])
    return text, ""


async def _judge(note: str, due_iso: str | None, time_from: str, tab_id: str | None,
                 written_at: str | None = None) -> tuple[dict[str, Any], bool]:
    """(bookkeeping fields of app/matters.py, whether the owner has dismissed this matter)."""
    from app import matters

    checked = await matters.check(WORKSPACE_DIR, note, due_iso or "", time_from, tab_id, written_at)
    return matters.fields_of(checked, time_from), bool(checked and checked.get("dismissed"))


_DISMISSED = "Not scheduled: the owner has said this matter does not matter to him. Do not take it up again."
_DEFAULT_TIME_FROM = "Caroline's own estimate"


_OWNER_NOT_MOVABLE = ("Not scheduled: this is the owner's own matter, and your schedule holds only your own tasks. Its "
                      "could not be put into his calendar as it is (its repetition or its time does not fit): put it there "
                      "yourself with owner_calendar_add (an rrule for a repeating one, remindMinutes [0]).")


def _schedule_path() -> Path:
    return Path(WORKSPACE_DIR) / "schedule.json"


def _load_reminders() -> list[dict[str, Any]]:
    from app import file_mirror

    text = file_mirror.read_text(_schedule_path())     # in the event loop: from memory, never the disk (plan 1d)
    if text is None:
        return []
    try:
        reminders = json.loads(text)
    except Exception:
        return []
    # Per explicit instruction (2026-10-15): a reminder scheduled before tabId
    # existed defaults to the primary tab -- same in-memory default every
    # caller would otherwise need its own copy of; never rewrites the file, a
    # read must not silently mutate what's on disk.
    for r in reminders:
        r.setdefault("tabId", _DEFAULT_TAB_ID)
    return reminders


def _save_reminders(reminders: list[dict[str, Any]]) -> None:
    from app import state_sync

    path = _schedule_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from app import file_mirror

    text = json.dumps(reminders, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")
    file_mirror.note_written(path, text)
    state_sync.changed(str(WORKSPACE_DIR), "schedule")   # a deletion goes by its tombstone (reminder_tombstones), never by absence


def _parse_field(text: str, lo: int, hi: int, name: str) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if step < 1:
            raise ValueError(f"{name}: step must be at least 1")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, b = base.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = int(base)
            end = hi if step_text else start
        if not (lo <= start <= hi and lo <= end <= hi and start <= end):
            raise ValueError(f"{name}: '{part}' is outside {lo}-{hi}")
        values.update(range(start, end + 1, step))
    if name == "weekday":
        values = {0 if v == 7 else v for v in values}
    return values


class _Cron:
    def __init__(self, expression: str) -> None:
        fields = expression.split()
        if len(fields) != 6:
            raise ValueError("cron needs exactly 6 fields: second minute hour day month weekday")
        parsed = [_parse_field(f, lo, hi, name) for f, (name, lo, hi) in zip(fields, _FIELD_RANGES)]
        self.seconds, self.minutes, self.hours, self.days, self.months, self.weekdays = parsed
        # Vixie-cron rule: if either day field is '*', both must match; otherwise either may.
        self.dom_star = fields[3].startswith("*")
        self.dow_star = fields[5].startswith("*")

    def _day_matches(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        dom_ok = d.day in self.days
        dow_ok = (d.isoweekday() % 7) in self.weekdays
        if self.dom_star or self.dow_star:
            return dom_ok and dow_ok
        return dom_ok or dow_ok

    def next_after(self, after: datetime) -> datetime:
        local_after = after.astimezone().replace(tzinfo=None, microsecond=0)
        start = local_after + timedelta(seconds=1)
        for offset in range(366 * 8):
            d = start.date() + timedelta(days=offset)
            if not self._day_matches(d):
                continue
            for h in sorted(self.hours):
                for m in sorted(self.minutes):
                    for s in sorted(self.seconds):
                        candidate = datetime(d.year, d.month, d.day, h, m, s)
                        if candidate >= start:
                            return candidate.astimezone()
        raise ValueError("cron expression never matches")


def _cron_for_legacy(due_at_iso: str, recurring: str | None, every_minutes: float | None) -> str:
    """Maps the old recurring / recurring_every_minutes arguments onto cron."""
    if recurring in ("daily", "weekly"):
        due = datetime.fromisoformat(due_at_iso)
        if due.tzinfo is None:
            due = due.astimezone()
        local = due.astimezone()
        weekday = "*" if recurring == "daily" else str((local.isoweekday() % 7))
        return f"{local.second} {local.minute} {local.hour} * * {weekday}"
    if every_minutes:
        minutes = int(every_minutes)
        if minutes < 60 and 60 % minutes == 0:
            return f"0 */{minutes} * * * *"
        if minutes % 60 == 0 and 24 % (minutes // 60) == 0:
            return f"0 0 */{minutes // 60} * * *"
        raise ValueError(f"an every-{minutes}-minutes repeat cannot be expressed exactly; pass a cron expression instead")
    raise ValueError("recurring needs recurring_every_minutes or daily/weekly")


def _migrate_legacy_recurrence(reminders: list[dict[str, Any]]) -> bool:
    changed = False
    for r in reminders:
        if r.get("fired") or r.get("cron"):
            continue
        if not (r.get("recurringCalendar") or r.get("recurringMs")):
            continue
        cal = r.get("recurringCalendar")
        ms = r.get("recurringMs") or 0
        try:
            if cal in ("daily", "weekly"):
                r["cron"] = _cron_for_legacy(r["dueAtIso"], cal, None)
            else:
                r["cron"] = _cron_for_legacy(r["dueAtIso"], None, ms / 60_000)
        except ValueError as exc:
            log_event("engine", "reminder_migration_failed", reminder_id=r.get("id"), error=str(exc))
            continue
        r.pop("recurringCalendar", None)
        r.pop("recurringMs", None)
        r["dueAtIso"] = _Cron(r["cron"]).next_after(datetime.now().astimezone()).isoformat()
        changed = True
        log_event("engine", "reminder_migrated_to_cron", reminder_id=r.get("id"), cron=r["cron"])
    return changed


def _schedule_text(cron_text: str | None, due_iso: str | None) -> str:
    return f"cron '{cron_text}'" if cron_text else f"once at {due_iso}"


async def _advise(note: str, schedule: str, pending: list[dict[str, Any]]) -> dict[str, Any] | None:
    """reminder.advisor (app/microagents/reminder_advisor.py) on a new reminder against
    the pending ones; None when there are none or on any failure -- then the reminder
    is simply created, as before."""
    if not pending:
        return None
    from app.plugins.voice_api import _run_local_microagent  # local: voice_api imports the plugin loader
    from app.microagents.reminder_advisor import REMINDER_ADVISOR

    existing = [{"id": r["id"], "note": r.get("note") or "", "schedule": _schedule_text(r.get("cron"), r.get("dueAtIso"))} for r in pending]
    try:
        result = await _run_local_microagent(REMINDER_ADVISOR, "app.microagents.reminder_advisor", {"new": {"note": note, "schedule": schedule}, "existing": existing})
    except Exception as exc:  # noqa: BLE001 -- a failed check must not lose the user's reminder
        log_event("engine", "reminder_advisor_failed", error=str(exc)[:200], error_type=type(exc).__name__)
        return None
    if not result or result.get("status") != "ok":
        log_event("engine", "reminder_advisor_failed", error=(result or {}).get("error"))
        return None
    output = result.get("output") or {}
    log_event("engine", "reminder_advisor_done", decision=output.get("decision"), id=output.get("id"), why=output.get("why"))
    return output


async def schedule_reminder(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    from app import akinakes_agents, pseudo_tab
    tab = get_tab_id() or ""
    if pseudo_tab.is_pseudo_tab_id(tab) and akinakes_agents.is_agent_activity(pseudo_tab.activity_id_from_pseudo(tab)):
        # An agent is woken by its own calendar (agent_calendar_add), so that Delete, Suspend and Stop everything reach it.
        return {"text": "An agent does not schedule reminders: put the time into your own calendar with agent_calendar_add.", "is_error": True}
    reminders = _load_reminders()
    cron_text = args.get("cron")
    try:
        if not cron_text and (args.get("recurring") or args.get("recurring_every_minutes")):
            cron_text = _cron_for_legacy(args.get("due_at_iso") or datetime.now().astimezone().isoformat(), args.get("recurring"), args.get("recurring_every_minutes"))
        if cron_text:
            cron = _Cron(cron_text)
            due = args.get("due_at_iso")
            first = datetime.fromisoformat(due) if due else cron.next_after(datetime.now().astimezone())
            if first.tzinfo is None:
                first = first.astimezone()
            if due and first <= datetime.now().astimezone():
                first = cron.next_after(first)
            due_iso = first.isoformat()
        else:
            cron = None
            # Issue #5 (2026-10-24): checked before it is saved -- an unparseable
            # date used to be stored as given and then broke every due check.
            due_iso = datetime.fromisoformat(str(args["due_at_iso"])).isoformat()
    except (ValueError, TypeError) as exc:
        return {"text": f"Invalid schedule: {exc}", "is_error": True}
    event_type = args.get("event_type") or "user"
    if event_type not in EVENT_TYPES:
        return {"text": f'Invalid event_type "{event_type}" -- must be one of {", ".join(EVENT_TYPES)}.', "is_error": True}
    # The note as a clear instruction (memory.formulate), and never one that cannot be understood on its own (2026-12-27).
    note, missing = await _formulate_note(str(args["note"]))
    if missing:
        return {"text": f"Not scheduled: the note cannot be understood on its own ({missing}). Write it so that it can.",
                "is_error": True}
    args = {**args, "note": note}
    time_from = str(args.get("time_from") or "").strip() or _DEFAULT_TIME_FROM
    judged, was_dismissed = await _judge(note, due_iso, time_from, get_tab_id())
    if was_dismissed:
        return {"text": _DISMISSED}
    # Whose it is, decided by reminder.whose: the owner's goes to his calendar, never here (2026-12-27).
    checked = await _whose(str(args["note"]), _schedule_text(cron_text if cron else None, due_iso))
    if checked and checked.get("whose") == OWNER:
        event = _to_owner_calendar(uuid.uuid4().hex, str(args["note"]), due_iso, cron_text if cron else None,
                                   str(checked.get("title") or ""), judged)
        if event is None:
            return {"text": _OWNER_NOT_MOVABLE, "is_error": True}
        return {"text": _owner_moved_text(event)}
    # Per explicit instruction (2026-10-29): an existing reminder on the same topic is
    # refined, not duplicated. The advisor's merge is handed back to the model, which
    # applies it with update_reminder (or corrects it); `separate` is for a reminder the
    # user really wants next to a similar one.
    if not args.get("separate"):
        pending = [r for r in reminders if not r.get("fired") and r.get("kind") != BACKUP_KIND]
        advice = await _advise(args["note"], _schedule_text(cron_text if cron else None, due_iso), pending)
        if advice and advice.get("decision") == "update":
            existing = next(r for r in pending if r["id"] == advice["id"])
            suggested_cron = (advice.get("cron") or "").strip() or None
            return {"text": (
                f"Not scheduled: reminder {existing['id']} already covers this topic "
                f"({_schedule_text(existing.get('cron'), existing.get('dueAtIso'))}): {existing.get('note')}\n\n"
                f"Refine it instead -- call update_reminder with id {existing['id']}. Suggested merged reminder"
                f"{f' (cron {suggested_cron!r})' if suggested_cron else ''}: {advice['note']}\n\n"
                "Check the suggestion before you apply it: fix anything it dropped or invented, and anything that "
                "contradicts the existing reminder's own rules (those win). Only if the user really wants a second, "
                "separate reminder on this topic, call schedule_reminder again with separate=true."
            )}
    reminder = {
        "id": uuid.uuid4().hex,
        "dueAtIso": due_iso,
        "note": args["note"],
        "createdAtIso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "fired": False,
        "priority": args.get("priority") or "priority",
        "cron": cron_text if cron else None,
        "eventType": event_type,
        "tabId": get_tab_id() or _DEFAULT_TAB_ID,
        "whose": OWN if checked else "unchecked",
        **judged,
    }
    reminders = _load_reminders()   # the checks took a while: the file may have moved on
    reminders.append(reminder)
    _save_reminders(reminders)
    # Per explicit instruction (2026-10-07): every scheduled reminder is also
    # a durable event-memory record, written automatically here -- not left
    # to Caroline's own discretion to log it a second time. See
    # app/event_memory.py's own doc comment for why this is separate from
    # working_memory.py's "events" category.
    remember_event(WORKSPACE_DIR, text=args["note"], due_at_iso=due_iso, source="schedule_reminder", reminder_id=reminder["id"])
    rec_text = f", repeats on cron '{cron_text}'" if cron_text else ""
    return {"text": f"Scheduled (id {reminder['id']}) for {due_iso} [{reminder['priority']}{rec_text}]: {args['note']}.{_INTERNAL}"}


async def update_reminder(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """Refines a pending reminder in place: same id, same lastReport (2026-10-29)."""
    reminders = _load_reminders()
    reminder = next((r for r in reminders if r.get("id") == args["id"] and not r.get("fired")), None)
    if reminder is None:
        return {"text": f"No pending reminder with id {args['id']}.", "is_error": True}
    try:
        if args.get("cron"):
            cron = _Cron(args["cron"])
            reminder["cron"] = args["cron"]
            reminder["dueAtIso"] = cron.next_after(datetime.now().astimezone()).isoformat()
        if args.get("due_at_iso"):
            due = datetime.fromisoformat(str(args["due_at_iso"]))
            if due.tzinfo is None:
                due = due.astimezone()
            if not args.get("cron"):
                reminder["cron"] = None
            reminder["dueAtIso"] = due.isoformat()
    except (ValueError, TypeError) as exc:
        return {"text": f"Invalid schedule: {exc}", "is_error": True}
    if args.get("event_type"):
        if args["event_type"] not in EVENT_TYPES:
            return {"text": f'Invalid event_type "{args["event_type"]}" -- must be one of {", ".join(EVENT_TYPES)}.', "is_error": True}
        reminder["eventType"] = args["event_type"]
    if args.get("priority"):
        reminder["priority"] = args["priority"]
    if args.get("note"):
        note, missing = await _formulate_note(str(args["note"]))
        if missing:
            return {"text": f"Not updated: the note cannot be understood on its own ({missing}). Write it so that it can.",
                    "is_error": True}
        reminder["note"] = note
    reminder["updatedAtIso"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if args.get("note") or args.get("cron") or args.get("due_at_iso"):
        # A changed reminder is checked again: what it became may be the owner's, or nothing he cares about (2026-12-27).
        time_from = str(args.get("time_from") or "").strip() or _DEFAULT_TIME_FROM
        judged, was_dismissed = await _judge(str(reminder["note"]), reminder.get("dueAtIso"), time_from, get_tab_id())
        if was_dismissed:
            _drop_moved(reminder["id"])
            return {"text": _DISMISSED}
        checked = await _whose(str(reminder["note"]), _schedule_text(reminder.get("cron"), reminder.get("dueAtIso")))
        if checked and checked.get("whose") == OWNER:
            event = _to_owner_calendar(reminder["id"], str(reminder["note"]), str(reminder["dueAtIso"]), reminder.get("cron"),
                                       str(checked.get("title") or ""), judged)
            if event is None:
                return {"text": _OWNER_NOT_MOVABLE, "is_error": True}
            _drop_moved(reminder["id"])
            return {"text": _owner_moved_text(event)}
        reminders = _load_reminders()   # the check took a while: the file may have moved on
        current = next((r for r in reminders if r.get("id") == reminder["id"]), None)
        if current is None:
            return {"text": f"No pending reminder with id {args['id']}.", "is_error": True}
        current.update({**reminder, **judged, "whose": OWN if checked else "unchecked"})
        reminder = current
    _save_reminders(reminders)
    forget_event_by_reminder_id(WORKSPACE_DIR, reminder["id"])
    remember_event(WORKSPACE_DIR, text=reminder["note"], due_at_iso=reminder["dueAtIso"], source="update_reminder", reminder_id=reminder["id"])
    log_event("engine", "reminder_updated", reminder_id=reminder["id"], fields=sorted(k for k in ("note", "cron", "due_at_iso", "priority", "event_type") if args.get(k)))
    rec_text = f", repeats on cron '{reminder['cron']}'" if reminder.get("cron") else ""
    return {"text": f"Updated {reminder['id']}: next {reminder['dueAtIso']} [{reminder['priority']}{rec_text}]: {reminder['note']}.{_INTERNAL}"}


async def list_reminders(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    pending = [r for r in _load_reminders() if not r.get("fired")]
    return {"text": json.dumps(pending, indent=2, ensure_ascii=False) if pending else "No pending reminders."}


async def cancel_reminder(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    before = _load_reminders()
    after = [r for r in before if r.get("id") != args["id"]]
    # Recorded even when the id is not in the file: the cloud copy may still hold it (see reminder_tombstones.py).
    mark_cancelled(WORKSPACE_DIR, args["id"])
    _save_reminders(after)
    # The reliable stop (2026-11-29): a firing already running, or waiting out a usage cap with its 90 s retry, is cut
    # off now -- it used to finish, or retry, after the cancel. The tombstone above is what pseudo_tab's gate reads.
    from app import pseudo_tab
    killed = pseudo_tab.kill_activity(args["id"])
    if killed:
        log_event("engine", "reminder_cancel_cut_running", reminder_id=args["id"], sessions=killed)
    removed = len(after) < len(before)
    if removed:
        forget_event_by_reminder_id(WORKSPACE_DIR, args["id"])  # it never happened -- don't keep a record of it
    return {"text": f"Cancelled {args['id']}.{_INTERNAL}" if removed else f"No pending reminder with id {args['id']}."}


def pending_of_tab(tab_id: str) -> list[dict[str, Any]]:
    """The one-off and recurring reminders still to fire for a real tab (the service backup is nobody's promise)."""
    return [r for r in _load_reminders()
            if not r.get("fired") and r.get("kind") != BACKUP_KIND and str(r.get("tabId") or _DEFAULT_TAB_ID) == tab_id]


def keep_promise(tab_id: str, note: str, due_iso: str, covered_by: str) -> str:
    """Owner's order 2026-12-25: a promise of hers to come back is kept for certain, at the time her words named.
    covered_by -- her pending reminder about the same work (turn.promise.return): kept when it fires no later than
    promised, brought forward to the promised time when it is later. Otherwise the backend schedules the return itself.
    -> "kept" | "moved" | "created"."""
    due = datetime.fromisoformat(due_iso)
    if due.tzinfo is None:
        due = due.astimezone()
    now = datetime.now().astimezone()
    if due < now:
        due = now   # the promised moment has already come while the turn was being read: the return is due at once
    reminders = _load_reminders()
    existing = next((r for r in reminders if covered_by and r.get("id") == covered_by and not r.get("fired")), None)
    if existing is not None:
        try:
            when = datetime.fromisoformat(str(existing.get("dueAtIso")))
            when = when if when.tzinfo else when.astimezone()
        except (TypeError, ValueError):
            when = None
        if when is not None and when <= due:
            return "kept"
        if existing.get("cron"):
            # A recurring reminder keeps its own rhythm: the promised return is a one-off of its own.
            existing = None
        else:
            existing["dueAtIso"] = due.isoformat()
            existing["updatedAtIso"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            _save_reminders(reminders)
            forget_event_by_reminder_id(WORKSPACE_DIR, existing["id"])
            remember_event(WORKSPACE_DIR, text=existing.get("note") or note, due_at_iso=existing["dueAtIso"], source="promised_return", reminder_id=existing["id"])
            log_event("engine", "promised_return_moved", tab_id=tab_id, reminder_id=existing["id"], due_at=existing["dueAtIso"], was=str(when))
            return "moved"
    reminder = {
        "id": uuid.uuid4().hex,
        "dueAtIso": due.isoformat(),
        "note": note,
        "createdAtIso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "fired": False,
        "priority": "priority",
        "cron": None,
        "eventType": "user",
        "tabId": tab_id,
        "source": "promised_return",
        "whose": OWN,   # her own promise to come back
        # ... to the owner's own work: it matters to him, and when she comes back is no date of his to confirm
        "importance": "grounded", "dateKind": "wakeup", "dateConfirmed": True,
    }
    reminders.append(reminder)
    _save_reminders(reminders)
    remember_event(WORKSPACE_DIR, text=note, due_at_iso=reminder["dueAtIso"], source="promised_return", reminder_id=reminder["id"])
    log_event("engine", "promised_return_scheduled", tab_id=tab_id, reminder_id=reminder["id"], due_at=reminder["dueAtIso"], note=note[:300])
    return "created"


# Reminders already resumed in this process (see set_reminder_awaiting_retry).
_resumed_this_process: set[str] = set()


def mark_reminder_running(reminder_id: str) -> None:
    """A reminder's turn has just started: it is marked like one waiting for a retry, so that a restart before its
    reply gets through runs it once more in the next process (pseudo_tab clears the mark when the reply is through).
    This process itself never resumes it -- the turn is running here."""
    _resumed_this_process.add(reminder_id)
    set_reminder_awaiting_retry(reminder_id, True)


def set_reminder_awaiting_retry(reminder_id: str, waiting: bool) -> None:
    """Marks a reminder whose turn is waiting out a usage cap in its own
    session (app/pseudo_tab.py keeps that session alive and lets its 90s
    retry run), and unmarks it once a real reply got through. The mark is in
    schedule.json so that it survives a restart: the waiting session does
    not, and without the mark the firing would be lost -- its time has
    already moved on. After a restart the due-check loop fires a marked
    reminder once more. An activity that is not a reminder (a sub-agent's
    own pseudo-session) has no record here and is left alone."""
    reminders = _load_reminders()
    for r in reminders:
        if r.get("id") != reminder_id:
            continue
        if bool(r.get("awaitingRetry")) == waiting:
            return
        if waiting:
            r["awaitingRetry"] = datetime.now().astimezone().isoformat()
        else:
            r.pop("awaitingRetry", None)
        _save_reminders(reminders)
        log_event("engine", "reminder_awaiting_retry_set", reminder_id=reminder_id, waiting=waiting)
        return


LAST_REPORT_MAX_CHARS = 2000


def set_reminder_last_report(reminder_id: str, text: str) -> None:
    """Keeps what a reminder's firing last reported to the user (2026-10-29): every
    firing now starts a fresh session (main.py's _on_reminder_due), and this is all
    of the earlier firings it is given -- enough to tell what is new since then. An
    activity that is not a reminder has no record here and is left alone."""
    reminders = _load_reminders()
    for r in reminders:
        if r.get("id") != reminder_id:
            continue
        r["lastReport"] = {"atIso": datetime.now().astimezone().isoformat(timespec="seconds"), "text": text[:LAST_REPORT_MAX_CHARS]}
        _save_reminders(reminders)
        return


_SOURCE_WORDS = {"letter": "a letter", "message": "a message", "invitation": "an invitation", "dialogue": "her dialogue with the owner",
                 "reminder": "a reminder Caroline wrote down"}
_LEGACY_TIME_FROM = "a reminder Caroline wrote down earlier"


def _real_tab(tab_id: Any) -> str:
    return str(tab_id or _DEFAULT_TAB_ID).split("-bg-")[0]


def _events_to_judge(now: datetime) -> list[dict[str, Any]]:
    """The events of the owner's calendar still ahead that nobody has judged yet (app/matters.py)."""
    from app import matters, user_calendar

    out = []
    for event in user_calendar.all_events(WORKSPACE_DIR):
        if matters.is_judged(event) or not machine.is_mine(str(WORKSPACE_DIR), event):
            continue
        ends = matters._moment(event.get("end") or event.get("start"))
        if event.get("rrule") or (ends is not None and ends > now):
            out.append(event)
    return out


async def sort_out_schedule() -> dict[str, int]:
    """Every record nobody has sorted yet: whether it matters to the owner and how sure its date is (matter.check; one
    he dismissed goes), and whose it is (reminder.whose): her own is marked hers; the owner's goes to his calendar and
    out of her schedule, or, when the calendar cannot hold its rhythm, stays marked as his. Then the events of his
    calendar nobody has judged: his own are his; one from a letter or a message is judged like a reminder. Counts."""
    from app import matters, user_calendar

    counts = {"own": 0, "moved": 0, "owner_kept": 0, "unchecked": 0, "dismissed": 0, "events": 0}
    for record in [r for r in _load_reminders() if _to_sort(r)]:
        judged: dict[str, Any] = {}
        if not matters.is_judged(record):
            judged, was_dismissed = await _judge(str(record.get("note") or ""), record.get("dueAtIso"),
                                                 str(record.get("dateSource") or _LEGACY_TIME_FROM), _real_tab(record.get("tabId")),
                                                 record.get("createdAtIso"))
            if was_dismissed:
                _drop_moved(str(record["id"]))
                counts["dismissed"] += 1
                continue
            if not matters.is_judged(judged):
                counts["unchecked"] += 1
                continue
        checked: dict[str, Any] | None = {"whose": record["whose"]} if record.get("whose") in (OWN, OWNER) else \
            await _whose(str(record.get("note") or ""), _schedule_text(record.get("cron"), record.get("dueAtIso")))
        if not checked:
            counts["unchecked"] += 1
            continue
        reminders = _load_reminders()
        current = next((r for r in reminders if r.get("id") == record.get("id") and _to_sort(r)), None)
        if current is None:
            continue   # fired, cancelled or changed meanwhile
        current.update(judged)
        if checked.get("whose") == OWNER and current.get("whose") != OWNER:
            event = _to_owner_calendar(str(current["id"]), str(current.get("note") or ""), str(current.get("dueAtIso")),
                                       current.get("cron"), str(checked.get("title") or ""),
                                       {k: current[k] for k in ("importance", "dateKind", "dateConfirmed", "dateSource") if k in current})
            if event is not None:
                _drop_moved(str(current["id"]))
                counts["moved"] += 1
                continue
            current["whose"] = OWNER
            counts["owner_kept"] += 1
            log_event("engine", "owner_reminder_kept_rhythm_not_movable", reminder_id=current.get("id"), cron=current.get("cron"))
        elif checked.get("whose") == OWN:
            current["whose"] = OWN
            counts["own"] += 1
        _save_reminders(reminders)
    for event in _events_to_judge(datetime.now().astimezone()):
        source = str(event.get("source") or "")
        if source.startswith("caldav:") or source == "page":
            user_calendar.mark(WORKSPACE_DIR, event["id"], **matters.owners_own())   # he put it there himself
            counts["events"] += 1
            continue
        note = str(event.get("title") or "") + (f" -- {event['description']}" if event.get("description") else "")
        time_from = _SOURCE_WORDS.get(source, source or "unknown")
        judged, was_dismissed = await _judge(note, str(event.get("start") or ""), time_from, _DEFAULT_TAB_ID, event.get("createdAt"))
        if was_dismissed and not event.get("remote"):
            user_calendar.delete(WORKSPACE_DIR, event["id"])
            counts["dismissed"] += 1
            continue
        if not matters.is_judged(judged):
            counts["unchecked"] += 1
            continue
        user_calendar.mark(WORKSPACE_DIR, event["id"], **judged)
        counts["events"] += 1
    log_event("engine", "schedule_sorted", **counts)
    return counts


async def _sort_out_safe() -> None:
    try:
        await sort_out_schedule()
    except Exception as exc:  # noqa: BLE001 -- what is left unsorted is tried on the next tick
        log_event("engine", "schedule_sort_failed", error=str(exc)[:200], error_type=type(exc).__name__)


def start_due_check_loop(on_due: Callable[[dict[str, Any]], bool], interval_s: float = 20.0,
                         on_questions: Callable[[], None] | None = None) -> asyncio.Task[None]:
    """Polls workspace/schedule.json and delivers every pending reminder whose
    time has passed. on_due returns whether it was actually delivered; an
    undelivered reminder stays pending and is retried on the next check.

    A reminder marked awaitingRetry (see set_reminder_awaiting_retry) is
    delivered once more, whatever its time, the first time this process sees
    it: after a restart its waiting session is gone. In a process where that
    session is still alive the delivery coalesces into it (main.py's
    _on_reminder_due) and nothing new runs."""

    def _check() -> None:
        reminders = _load_reminders()
        changed = _migrate_legacy_recurrence(reminders)
        now = datetime.now().astimezone()
        for r in reminders:
            if not machine.is_mine(str(WORKSPACE_DIR), r):
                continue   # fired by the machine it was made on (app/machine.py)
            resume = bool(r.get("awaitingRetry")) and r.get("id") not in _resumed_this_process
            if not is_sorted(r):
                continue   # whose it is is not known yet: sort_out_schedule decides first (2026-12-27)
            if r.get("fired") and not resume:
                continue
            try:
                due = datetime.fromisoformat(str(r["dueAtIso"]))
                if due.tzinfo is None:
                    due = due.astimezone()
            except (KeyError, ValueError, TypeError, OverflowError) as exc:
                # Issue #5 (2026-10-24): one broken entry (an old one, saved before
                # dates were checked) is set aside and the others still fire --
                # it used to abort the whole check, every tick, forever.
                if not r.get("invalidDue"):
                    r["invalidDue"] = f"{type(exc).__name__}: {exc}"
                    changed = True
                    log_event("engine", "reminder_due_unparseable", reminder_id=r.get("id"), due=r.get("dueAtIso"), error=r["invalidDue"])
                continue
            due_by_time = due <= now and not r.get("fired")
            if not due_by_time and not resume:
                continue
            try:
                delivered = on_due(r)
            except Exception as exc:
                log_event("engine", "due_check_on_due_failed", reminder_id=r.get("id"), error=str(exc))
                delivered = False
            if not delivered:
                continue
            if resume:
                _resumed_this_process.add(r["id"])
                log_event("engine", "reminder_resumed_awaiting_retry", reminder_id=r.get("id"), awaiting_since=r.get("awaitingRetry"))
            if not due_by_time:
                continue
            changed = True
            if r.get("cron"):
                try:
                    r["dueAtIso"] = _Cron(r["cron"]).next_after(now).isoformat()
                except (ValueError, TypeError, OverflowError) as exc:
                    # Delivered already; a broken cron must not lose that (the save
                    # below) nor deliver it again every tick.
                    r["fired"] = True
                    r["invalidDue"] = f"{type(exc).__name__}: {exc}"
                    log_event("engine", "reminder_cron_unusable", reminder_id=r.get("id"), cron=r.get("cron"), error=r["invalidDue"])
            else:
                r["fired"] = True
        if changed:
            _save_reminders(reminders)

    def _check_safe() -> None:
        try:
            _check()
        except Exception as exc:  # noqa: BLE001 -- a bad entry must not stop future checks
            log_event("engine", "due_check_tick_failed", error=str(exc), error_type=type(exc).__name__)

    sorting: list[asyncio.Task[Any]] = []

    def _sort_if_needed() -> None:
        if sorting and not sorting[0].done():
            return
        sorting.clear()
        try:
            if any(_to_sort(r) for r in _load_reminders()) or _events_to_judge(datetime.now().astimezone()):
                sorting.append(asyncio.ensure_future(_sort_out_safe()))
        except Exception as exc:  # noqa: BLE001 -- the due check goes on
            log_event("engine", "schedule_sort_start_failed", error=str(exc)[:200])

    def _questions_safe() -> None:
        # What the owner is to be asked about his matters (app/matters.py) goes out on the same ticks.
        if on_questions is None:
            return
        try:
            on_questions()
        except Exception as exc:  # noqa: BLE001 -- the due check goes on
            log_event("engine", "matter_questions_failed", error=str(exc)[:200], error_type=type(exc).__name__)

    def _sync() -> None:
        # her rules, schedule, the owner's calendar and matters, in step with the account's other machines
        try:
            state_sync.tick(str(WORKSPACE_DIR))
        except Exception as exc:  # noqa: BLE001 -- the due check goes on
            log_event("engine", "state_sync_tick_failed", error=str(exc)[:200])

    async def _loop() -> None:
        _sync()
        _sort_if_needed()
        _check_safe()
        _questions_safe()
        while True:
            await asyncio.sleep(interval_s)
            _sync()
            _sort_if_needed()
            _check_safe()
            _questions_safe()

    log_event("engine", "due_check_loop_starting", interval_s=interval_s)
    return supervise("due_check", _loop)


async def matters_open(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """The matters she has asked the owner about and he has not answered yet."""
    from app import matters, user_calendar

    lines = []
    for r in _load_reminders():
        if not r.get("fired") and (r.get("importance") == matters.ASKED or (r.get("dateConfirmed") is False and r.get("dateAskedAt"))):
            lines.append(f"reminder:{r['id']} -- {r.get('note')} -- {r.get('dueAtIso')}"
                         f"{' [asked whether it matters]' if r.get('importance') == matters.ASKED else ''}"
                         f"{' [date not confirmed]' if r.get('dateConfirmed') is False else ''}")
    for e in user_calendar.all_events(WORKSPACE_DIR):
        if e.get("importance") == matters.ASKED or (e.get("dateConfirmed") is False and e.get("dateAskedAt")):
            lines.append(f"event:{e['id']} -- {e.get('title')} -- {e.get('start')}"
                         f"{' [asked whether it matters]' if e.get('importance') == matters.ASKED else ''}"
                         f"{' [date not confirmed]' if e.get('dateConfirmed') is False else ''}")
    return {"text": "\n".join(lines) if lines else "No question about the owner's matters is waiting for his answer."}


async def matter_answer(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    from app import matters

    important = args.get("important")
    text = matters.answer(WORKSPACE_DIR, str(args.get("ref") or ""), important if isinstance(important, bool) else None,
                          args.get("date_right") if isinstance(args.get("date_right"), bool) else None,
                          str(args.get("new_date") or "").strip() or None)
    return {"text": text + _INTERNAL, "is_error": text.startswith("No such matter")}


def _usage_instructions() -> str:
    return "\n\n".join((
        "schedule_reminder, update_reminder and cancel_reminder are YOUR OWN scheduler: your wake-ups, checks and "
        "routines. Setting, changing or cancelling one is your internal business -- never tell the owner that you did, "
        "and do not announce it afterwards either (he only needs the outcome when a firing has something to report). "
        "What the OWNER has in his life -- an appointment, a meeting, a deadline, anything he asks to be reminded of "
        "('remind me at 5 to call Anna') -- is not a reminder of yours: it goes into his calendar with owner_calendar_add "
        "(a reminder at the time itself: remindMinutes [0]) and the calendar reminds him. Your schedule enforces this itself: "
        "whatever you schedule that is his goes to his calendar, never into your schedule.",
        "For ANY periodic/recurring task (checking something on a schedule, a daily/weekly routine, a birthday or "
        "anniversary) pass a `cron` expression to schedule_reminder. It is ONE reminder that the backend keeps "
        "repeating on its own -- never write 'reschedule this for later' into the note and rely on yourself to do "
        "it, because that silently stops the first time a turn fails or gets interrupted. This is the ONLY "
        "correct way to check something again later, including a one-off 'wait N seconds/minutes and check back' "
        "-- you have no tool that lets you schedule your own wake-up or re-check yourself from inside your own "
        "current turn; schedule_reminder is what exists for exactly that.\n"
        "cron has 6 fields, local time: second minute hour day-of-month month day-of-week (Sunday = 0). "
        "Examples: '0 0 9 * * *' every day at 09:00; '0 30 17 * * 6' every Saturday at 17:30; '0 0 */2 * * *' every 2 hours.",
        "One reminder per topic. When the user adds to or changes something a reminder already does (another "
        "mailbox for the same report, a new point to watch, a different time), refine that reminder with "
        "update_reminder -- never add a second one next to it. schedule_reminder checks this itself: if an existing "
        "reminder covers the topic it schedules nothing and hands you a suggested merge for update_reminder.",
        "Where a time comes from, pass it as time_from: the owner's own words (quote them), a letter or a message (say "
        "which), or nothing when it is your own choice of when to come back to your work. A date the owner has not "
        "named or confirmed is only expected, never certain: say so when you speak of it. You ask him about such dates "
        "and about matters you have no grounds to think matter to him -- the questions come to you by themselves, never "
        "ask them on your own. When he answers one of them, call matters_open to see what was asked, then "
        "matter_answer for each matter he answered (a plain no to whether it matters drops it for good).",
        follow_explicit_parameters_instruction(),
    ))


PLUGIN = Plugin(
    name="scheduler",
    usage_instructions=_usage_instructions(),
    tools=[
        PluginTool(
            "schedule_reminder",
            "Schedule a reminder/task for yourself (Caroline) to act on, surviving app restarts. Your own business -- do not tell the owner you set it; the owner's own events and reminders go to his calendar (owner_calendar_add) instead. When it comes due "
            "you will be prompted with the note text automatically, without the user saying anything. Use due_at_iso "
            "for a one-off time. For a repeating task pass cron (6 fields: second minute hour day month weekday, local "
            "time, Sunday=0) instead -- the one reminder keeps repeating. priority controls what happens if it comes "
            "due mid-conversation: 'priority' (default) fires regardless; 'background' waits until there is no live "
            "back-and-forth -- use it for routine chores. event_type controls how it's delivered: 'user' (default) "
            "is for anything whose OUTCOME the user cares about (a mailbox check, a scheduled follow-up) -- no "
            "live progress chatter while it runs, but you still report the result when done. 'service' is for your "
            "own routine upkeep that doesn't concern the user at all (e.g. a memory/notes backup) -- also no "
            "progress chatter, AND stays completely silent afterward (reply [[NO_UPDATE]]) unless something is "
            "actually broken. If a pending reminder already covers the same topic, nothing is scheduled: you get "
            "its id and a suggested merge to apply with update_reminder. separate=true schedules it anyway -- only "
            "when the user really wants a second reminder on that topic.",
            {
                "due_at_iso": str | None, "note": str, "priority": str | None, "cron": str | None,
                "recurring": str | None, "recurring_every_minutes": float | None, "event_type": str | None,
                "separate": bool | None, "time_from": str | None,
            }, schedule_reminder,
        ),
        PluginTool(
            "update_reminder",
            "Refine a pending reminder in place (see list_reminders for ids): a new note (give the WHOLE note, not "
            "just the change), a new cron or due_at_iso, priority, event_type. Only the fields you pass change; the "
            "reminder keeps its id and what it reported last time.",
            {
                "id": str, "note": str | None, "cron": str | None, "due_at_iso": str | None,
                "priority": str | None, "event_type": str | None, "time_from": str | None,
            }, update_reminder,
        ),
        PluginTool(
            "list_reminders",
            "List reminders that have been scheduled but haven't fired yet (agent_list shows them with the standing agents and what each has spent).",
            {}, list_reminders,
        ),
        PluginTool(
            "matters_open",
            "The questions you put to the owner about his matters (does it matter to him, is its date right) that he has "
            "not answered yet, each with its ref for matter_answer.",
            {}, matters_open,
        ),
        PluginTool(
            "matter_answer",
            "Record what the owner answered about one matter (ref from matters_open): important false drops it for good "
            "(only on his plain no), true keeps it; date_right true confirms its date; new_date (ISO 8601) is the date he "
            "gave instead.",
            {"ref": str, "important": bool | None, "date_right": bool | None, "new_date": str | None}, matter_answer,
        ),
        PluginTool(
            "cancel_reminder",
            "Cancel a previously scheduled reminder by its id (see list_reminders).",
            {"id": str}, cancel_reminder,
        ),
    ],
)
