"""The calendar watch: Caroline as the owner's calendar (owner's order, 2026-12-02; 2026-12-09).

The owner's calendar is app/user_calendar.py -- the one source of truth for his own events, however they reached her.
His CalDAV calendar (app/plugins/calendar_plugin.py, account "owner") is read every few minutes and mirrored into it;
her own CalDAV account is her own business and is never read out to him. From the calendar, the owner is told:

  * at each reminder the event itself carries (its VALARMs, as a calendar app would);
  * for an event with none: an hour before and fifteen minutes before it starts (owner's choice);
  * every morning, the day's events, at the time the owner set (default 08:00; calendar_set_digest_time);
  * when an event appears, moves, changes or is cancelled in the coming weeks (an invitation someone sent, a change).

Every timing (how often, how far ahead, how long before, the digest's time) is an owner's setting
(app/owner_settings.py); the constants below are only the defaults of a pure function.

A reminder whose moment passed while Caroline was off still comes, late, if the event has not started yet. The first
reading of an account only records what is there. State: calendar_watch.json in the workspace."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from app.logging_setup import log_event

DEFAULT_LEADS = (timedelta(hours=1), timedelta(minutes=15))
LOOK_BACK = timedelta(days=1)
FIRED_KEEP = timedelta(days=3)
LATE_AT_START = timedelta(minutes=10)   # a reminder at the very start still comes this long after it
DIGEST_LATE = timedelta(hours=4)        # later than this after its time the day's digest is skipped
LOCAL_EVERY_S = 30.0                    # the owner's own calendar is read from disk this often


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "calendar_watch.json"


def load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(workspace_dir: str, data: dict[str, Any]) -> None:
    from app import file_writes

    file_writes.write_text_now(_path(workspace_dir), json.dumps(data, ensure_ascii=False, indent=1))


async def save_async(workspace_dir: str, data: dict[str, Any]) -> None:
    """The watch's own save (2026-12-23): on a worker thread, and only when the state changed (app/file_writes.py)."""
    from app import file_writes

    await file_writes.write_json(_path(workspace_dir), data, ensure_ascii=False, indent=1)


# The owner's settings (app/owner_settings.py): every timing here is his to change in the dialogue.
def digest_time(workspace_dir: str) -> str:
    from app import owner_settings
    return owner_settings.get(workspace_dir, "calendar.digest_time")


def set_digest_time(workspace_dir: str, value: str) -> str:
    """Stores "HH:MM" (24-hour, local time); returns it normalized."""
    from app import owner_settings
    return owner_settings.set_value(workspace_dir, "calendar.digest_time", value)


def _leads(workspace_dir: str) -> tuple[timedelta, ...]:
    from app import owner_settings
    return tuple(timedelta(minutes=m) for m in owner_settings.get(workspace_dir, "calendar.reminder_minutes_before"))


def _setting(workspace_dir: str, key: str) -> Any:
    from app import owner_settings
    return owner_settings.get(workspace_dir, key)


# --- reading events ---------------------------------------------------------------------------------------------------

def _local(value: Any) -> datetime | date:
    if isinstance(value, datetime):
        return value.astimezone() if value.tzinfo else value.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return value


def _person(value: Any) -> dict[str, str]:
    address = str(value)
    address = address[7:] if address.lower().startswith("mailto:") else address
    params = getattr(value, "params", {}) or {}
    return {"email": address, "name": str(params.get("CN") or ""), "status": str(params.get("PARTSTAT") or "").lower()}


def events_from_ics(text: str | bytes, calendar_name: str = "") -> list[dict[str, Any]]:
    """Every VEVENT of a calendar object: uid, rid (recurrence id, "" for a single event), summary, location, start,
    end (aware local datetimes, or dates for all-day events), allDay, and alarms (the moments its VALARMs ring)."""
    import icalendar

    out = []
    for comp in icalendar.Calendar.from_ical(text).walk("VEVENT"):
        start = comp.get("DTSTART")
        if start is None:
            continue
        start = _local(start.dt)
        end_prop = comp.get("DTEND")
        end = _local(end_prop.dt) if end_prop is not None else start
        all_day = not isinstance(start, datetime)
        rid_prop = comp.get("RECURRENCE-ID")
        rid = _local(rid_prop.dt).isoformat() if rid_prop is not None else ""
        alarms = []
        for alarm in comp.walk("VALARM"):
            trigger = alarm.get("TRIGGER")
            if trigger is None:
                continue
            value = trigger.dt
            if isinstance(value, timedelta):
                related_end = str(trigger.params.get("RELATED", "START")).upper() == "END"
                base = end if related_end else start
                if isinstance(base, datetime):
                    alarms.append(base + value)
            elif isinstance(value, datetime):
                alarms.append(_local(value))
        listed = comp.get("ATTENDEE")
        listed = [] if listed is None else listed if isinstance(listed, list) else [listed]
        organizer = comp.get("ORGANIZER")
        rrule = comp.get("RRULE")
        out.append({"attendees": [_person(a) for a in listed],
                    "organizer": _person(organizer) if organizer is not None else None,
                    "sequence": int(comp.get("SEQUENCE") or 0),
                    "rrule": rrule.to_ical().decode() if rrule is not None else "",
                    "uid": str(comp.get("UID") or ""), "rid": rid, "summary": str(comp.get("SUMMARY") or "(no title)"),
                    "location": str(comp.get("LOCATION") or ""), "start": start, "end": end, "allDay": all_day,
                    "alarms": alarms, "calendar": calendar_name})
    return out


def _read_account(creds: dict[str, Any], start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Blocking (caldav): the events of every calendar of an account in a range, recurring ones expanded."""
    import caldav

    principal = caldav.DAVClient(url=creds["url"], username=creds["username"], password=creds["password"]).principal()
    events = []
    for calendar in principal.calendars():
        for found in calendar.search(start=start, end=end, event=True, expand=True):
            events += events_from_ics(found.data, calendar.name or "")
    return events


def _key(event: dict[str, Any]) -> str:
    return f"{event['uid']}|{event['rid'] or ''}"


def _when(value: datetime | date) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if isinstance(value, datetime) else value.strftime("%Y-%m-%d (all day)")


def _brief(event: dict[str, Any]) -> dict[str, str]:
    return {"summary": event["summary"], "location": event["location"], "start": _when(event["start"]),
            "end": _when(event["end"])}


# --- what to tell -----------------------------------------------------------------------------------------------------

def due_reminders(events: list[dict[str, Any]], fired: dict[str, float], now: datetime,
                  leads: tuple[timedelta, ...] = DEFAULT_LEADS) -> list[tuple[str, dict[str, Any], datetime]]:
    """(fired-key, event, moment) for every reminder whose moment has come and whose event has not started yet -- or,
    for a reminder at the very start (a reminder the owner asked for at a time), has started not long ago."""
    due = []
    for event in events:
        start = event["start"]
        if event["allDay"] or not isinstance(start, datetime) or event.get("noReminder"):
            continue
        moments = event["alarms"] or [start - lead for lead in leads]
        for moment in moments:
            key = f"{_key(event)}|{start.isoformat()}|{moment.isoformat()}"
            if moment > now or key in fired:
                continue
            if start <= now and not (moment >= start and now - moment <= LATE_AT_START):
                continue
            due.append((key, event, moment))
    return due


def changes(before: dict[str, dict[str, str]], events: list[dict[str, Any]], now: datetime,
            window_end_before: datetime) -> list[str]:
    """Lines saying what appeared, changed or was cancelled since the last reading, among events still ahead."""
    lines = []
    current = {_key(e): e for e in events}
    for key, event in current.items():
        start = event["start"]
        ahead = start > now if isinstance(start, datetime) else start >= now.date()
        if not ahead:
            continue
        old = before.get(key)
        new = _brief(event)
        if old is None:
            starts_at = start if isinstance(start, datetime) else datetime.combine(start, datetime.min.time()).astimezone()
            if starts_at < window_end_before:   # not merely come into the window as days passed
                lines.append(f"NEW: {new['summary']}, {new['start']} - {new['end']}" + (f", {new['location']}" if new["location"] else ""))
        elif old != new:
            moved = [f"{field}: {old.get(field)} -> {new[field]}" for field in ("start", "end", "summary", "location") if old.get(field) != new[field]]
            lines.append(f"CHANGED: {new['summary']} ({'; '.join(moved)})")
    for key, old in before.items():
        if key in current:
            continue
        try:
            starts = datetime.strptime(old["start"][:16], "%Y-%m-%d %H:%M").astimezone()
        except ValueError:
            starts = datetime.strptime(old["start"][:10], "%Y-%m-%d").astimezone()
        if now < starts < window_end_before:
            lines.append(f"CANCELLED or removed: {old['summary']}, {old['start']}")
    return lines


def day_digest(events: list[dict[str, Any]], day: date) -> list[str]:
    todays = []
    for event in events:
        start = event["start"]
        start_day = start.date() if isinstance(start, datetime) else start
        end = event["end"]
        end_day = end.date() if isinstance(end, datetime) else end - timedelta(days=1) if event["allDay"] else end
        if start_day <= day <= max(start_day, end_day):
            todays.append(event)
    todays.sort(key=lambda e: (not e["allDay"], e["start"].timestamp() if isinstance(e["start"], datetime) else 0.0))
    return [("(date not confirmed) " if e.get("tentative") else "") + ("all day: " if e["allDay"] else f"{e['start'].strftime('%H:%M')}-{e['end'].strftime('%H:%M') if isinstance(e['end'], datetime) else ''}: ")
            + e["summary"] + (f" ({e['location']})" if e["location"] else "") for e in todays]


# --- the loop ---------------------------------------------------------------------------------------------------------

ACCOUNT_LABEL = {"owner": "the owner's calendar", "self": "your own calendar"}


async def tick(workspace_dir: str, deliver: Callable[[str], None], read: Callable[..., list[dict[str, Any]]] | None = None,
               now: datetime | None = None, sync: bool = True) -> None:
    """One look at the owner's calendar, and whatever it calls for told to him. `sync`: first read his CalDAV calendar
    and bring it into the calendar (the local file is read every time, the server only now and then)."""
    from app import user_calendar
    from app.plugins import calendar_plugin

    now = now or datetime.now().astimezone()
    read = read or _read_account
    state = load(workspace_dir)
    fired: dict[str, float] = state.setdefault("fired", {})
    snapshots: dict[str, Any] = state.setdefault("snapshots", {})
    ahead = timedelta(days=float(_setting(workspace_dir, "calendar.changes_ahead_days")))
    leads = _leads(workspace_dir)
    window_end_before = datetime.fromtimestamp(state.get("readAt") or now.timestamp()).astimezone() + ahead
    notes: list[str] = []
    account = "owner"
    creds = calendar_plugin._load_local(account) if sync else None
    if creds and all(creds.get(k) for k in ("url", "username", "password")):
        try:
            events = await asyncio.to_thread(read, creds, now - LOOK_BACK, now + ahead)
        except Exception as exc:  # noqa: BLE001 -- a trouble with the server never stops the owner's own events
            log_event("engine", "calendar_watch_read_failed", account=account, error=f"{type(exc).__name__}: {exc}"[:200])
            events = None
        if events is not None:
            counts = user_calendar.mirror(workspace_dir, account, events, now - LOOK_BACK, now + ahead)
            if any(counts.values()):
                log_event("engine", "calendar_watch_mirrored", account=account, **counts)
            if account in snapshots:
                lines = changes(snapshots[account], events, now, window_end_before)
                if lines:
                    notes.append(f"[Calendar changes in {ACCOUNT_LABEL[account]} since the last reading:\n- " + "\n- ".join(lines)
                                 + "\nTell the owner in one short message.]")
            snapshots[account] = {_key(e): _brief(e) for e in events}
            state["readAt"] = now.timestamp()
    all_events = user_calendar.to_watch_events(workspace_dir, now - LOOK_BACK, now + ahead)
    from app import machine

    # an event's alarm is given by the machine it was made on (app/machine.py); the day's digest lists them all
    for key, event, moment in due_reminders([e for e in all_events if machine.is_mine(workspace_dir, e)], fired, now, leads):
        fired[key] = now.timestamp()
        minutes = round((event["start"] - now).total_seconds() / 60)
        late = (now - moment) > timedelta(minutes=10)
        when = f"in {minutes} minute(s)" if minutes > 0 else "now"
        notes.append(
            f"[Calendar reminder ({ACCOUNT_LABEL[account]}): "
            f"\"{event['summary']}\" starts at {event['start'].strftime('%H:%M')} ({_when(event['start'])}), {when}"
            f"{', at ' + event['location'] if event['location'] else ''}"
            + (" -- this reminder is late: Caroline was not running at its moment" if late else "")
            + (" -- its date is not confirmed by the owner: say it is the expected date, not a certain one"
               if event.get("tentative") else "")
            + ". Tell the owner now, in one short message.]")
    hh, mm = (int(p) for p in digest_time(workspace_dir).split(":"))
    today = now.date()
    if state.get("digestDate") != today.isoformat() and (now.hour, now.minute) >= (hh, mm) \
            and (account in snapshots or user_calendar.has_any(workspace_dir)):
        if now - now.replace(hour=hh, minute=mm, second=0, microsecond=0) <= DIGEST_LATE:   # a morning digest is not an afternoon one
            lines = day_digest(all_events, today)
            notes.append(f"[Morning calendar digest for {today.isoformat()}: "
                         + ("\n- " + "\n- ".join(lines) if lines else "no events today")
                         + "\nTell the owner in one short message: the day's events in order.]")
        state["digestDate"] = today.isoformat()
    cutoff = (now - FIRED_KEEP).timestamp()
    state["fired"] = {k: v for k, v in fired.items() if v >= cutoff}
    await save_async(workspace_dir, state)
    for note in notes:
        log_event("engine", "calendar_watch_told", note=note[:160])
        deliver(note)


def start_calendar_watch(workspace_dir: str, deliver: Callable[[str], None],
                         ready: Callable[[], bool] = lambda: True) -> "asyncio.Task[None]":
    """`ready()` says whether there is someone to tell now: until then nothing is read (and nothing marked told)."""
    from app.task_supervisor import supervise

    async def _loop() -> None:
        next_sync = 0.0
        while True:
            if not ready():
                await asyncio.sleep(10.0)
                continue
            due_sync = time.time() >= next_sync
            try:
                await tick(workspace_dir, deliver, sync=due_sync)
            except Exception as exc:  # noqa: BLE001 -- a bad reading never kills the watch
                log_event("engine", "calendar_watch_tick_failed", error=f"{type(exc).__name__}: {exc}"[:200])
            if due_sync:
                next_sync = time.time() + float(_setting(workspace_dir, "calendar.check_every_minutes")) * 60
            await asyncio.sleep(LOCAL_EVERY_S)

    return supervise("calendar_watch", _loop)
