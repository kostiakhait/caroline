"""The owner's calendar -- Caroline keeps it, and it is the one source of truth for the owner's own events
(owner's order, 2026-12-09).

What is in it: every event of the OWNER'S life, whatever way it reached Caroline -- told in the dialogue, found in a
letter or a messenger note (app/auto_reminders.py), an invitation (.ics) that came with a letter, the owner's CalDAV
calendar (mirrored in by app/calendar_watch.py), or added on the calendar page (app/user_calendar_api.py). Her OWN
internal events (her reminders and tasks in schedule.json, her event memory, her own CalDAV account) stay where they
are and never come here; she does not tell the owner about creating or deleting them.

One file in the workspace, user_calendar.json. An event:

  id, title, start, end, allDay, location, description,
  rrule        RFC 5545 recurrence ("FREQ=WEEKLY;COUNT=5"), or ""; exdates = the days of it that were deleted
  alarms       minutes before the start at which she tells the owner; null = the owner's default
               (settings calendar.reminder_minutes_before), [] = no reminder at all
  source       where it came from: "dialogue", "page", "letter", "message", "invitation", "caldav:owner", ...
  sourceRef    the source's own key (an invitation's UID), so that the same thing is never stored twice
  remote       {"account", "uid", "rid"} for a mirrored CalDAV event: edits and deletes go back to the server

Participants (2026-12-09):
  attendees    [{"email", "name", "status"}], status needs-action / accepted / tentative / declined
  organizer    {"email", "name"} of whoever invites; none, or one of the owner's own mailboxes: the owner's event
  uid, sequence  the invitation's identity and revision, as sent or received
  mailbox      the owner's mailbox an invitation came to (it answers from there)
  myStatus     the owner's own answer to somebody else's invitation
  tzid         the zone the event happens in (needed to invite people to a recurring one)
  sent         what the participants were last sent: {"emails", "sequence", "print"} (app/invitations.py)
Sending is never done here: app/invitations.py writes the letter, and it goes out only by the owner's hand.

A timed event's start/end are ISO 8601 with a UTC offset; an all-day event's are dates, `end` being its LAST day.
Times are read in the zone the caller names (tzid), else in the owner's local zone."""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any

FILE_NAME = "user_calendar.json"
MAX_OCCURRENCES = 2000
_lock = threading.RLock()


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / FILE_NAME


def _load(workspace_dir: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    events = data.get("events") if isinstance(data, dict) else None
    return [e for e in events if isinstance(e, dict) and e.get("id")] if isinstance(events, list) else []


def _save(workspace_dir: str, events: list[dict[str, Any]]) -> None:
    from app import state_sync

    before = state_sync.ids_in_file(workspace_dir, "calendar")
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"events": events}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    # an event this save dropped is deleted on the account's other machines too (app/state_sync.py); his CalDAV's are not shared
    state_sync.removed(workspace_dir, "calendar", before - {str(e.get("id")) for e in events})
    state_sync.changed(workspace_dir, "calendar")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


STATUSES = ("needs-action", "accepted", "tentative", "declined")
_ADDRESS = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+$")


def people(value: Any, previous: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Participants from addresses, "Name <address>" or {"email","name","status"}; a known one keeps its answer."""
    from email.utils import getaddresses

    if value in (None, ""):
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    known = {p["email"].lower(): p for p in previous or []}
    out: dict[str, dict[str, Any]] = {}
    for item in items:
        if isinstance(item, dict):
            pairs = [(str(item.get("name") or ""), str(item.get("email") or ""))]
            status = str(item.get("status") or "").lower()
        else:
            pairs, status = getaddresses([str(item)]), ""
        for name, address in pairs:
            address = address.strip()
            if not _ADDRESS.match(address):
                raise ValueError(f'"{address or item}" is not an e-mail address')
            old = known.get(address.lower()) or {}
            out[address.lower()] = {"email": address, "name": name.strip() or old.get("name") or "",
                                    "status": status if status in STATUSES else old.get("status") or "needs-action"}
    return list(out.values())


# --- times ------------------------------------------------------------------------------------------------------------

def _zone(tzid: str | None):
    if tzid:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(tzid)
        except Exception as exc:  # noqa: BLE001 -- unknown zone name
            raise ValueError(f'unknown time zone "{tzid}"') from exc
    return datetime.now().astimezone().tzinfo


def parse_moment(value: Any, tzid: str | None = None) -> datetime | date:
    """ISO 8601 date or date-time. A time without an offset is read in `tzid`, else in the local zone."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("a time is empty")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f'"{text}" is not an ISO 8601 date or time') from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=_zone(tzid))


def _as_local(moment: datetime) -> datetime:
    return moment.astimezone()


def _start_dt(event: dict[str, Any]) -> datetime:
    """The event's first start as an aware local datetime (an all-day event: its first midnight)."""
    start = parse_moment(event["start"])
    if isinstance(start, datetime):
        return _as_local(start)
    return datetime.combine(start, dtime.min).astimezone()


def normalize(fields: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """The event the fields describe (over `base` when updating): validated, times in the stored form. Raises ValueError."""
    event = dict(base or {})
    tzid = str(fields.get("tzid") or "").strip() or None
    for key in ("title", "location", "description", "rrule", "source", "sourceRef", "uid", "tzid", "mailbox", "myStatus"):
        if key in fields and fields[key] is not None:
            event[key] = str(fields[key]).strip()
    if "allDay" in fields and fields["allDay"] is not None:
        event["allDay"] = bool(fields["allDay"])
    all_day = bool(event.get("allDay"))
    if not str(event.get("title") or "").strip():
        raise ValueError('an event needs a "title"')
    if "start" in fields and fields["start"] not in (None, ""):
        start = parse_moment(fields["start"], tzid)
    elif event.get("start"):
        start = parse_moment(event["start"])
    else:
        raise ValueError('an event needs a "start" (ISO 8601)')
    if "end" in fields and fields["end"] not in (None, ""):
        end = parse_moment(fields["end"], tzid)
    elif fields.get("durationMinutes") not in (None, "") and isinstance(start, datetime):
        end = start + timedelta(minutes=int(fields["durationMinutes"]))
    elif event.get("end") and "start" not in fields:
        end = parse_moment(event["end"])
    elif event.get("end") and event.get("start") and isinstance(start, datetime):
        # the start moved, the length stays
        old_start, old_end = parse_moment(event["start"]), parse_moment(event["end"])
        end = start + (old_end - old_start) if isinstance(old_start, datetime) and isinstance(old_end, datetime) else None
    else:
        end = None
    if all_day:
        first = start.date() if isinstance(start, datetime) else start
        last = end.date() if isinstance(end, datetime) else end
        if last is None or last < first:
            last = first
        event["start"], event["end"] = first.isoformat(), last.isoformat()
    else:
        if not isinstance(start, datetime):
            # a date given for a timed event: a whole-day event after all
            event["allDay"] = True
            last = end.date() if isinstance(end, datetime) else (end or start)
            event["start"], event["end"] = start.isoformat(), max(last, start).isoformat()
        else:
            if not isinstance(end, datetime):
                end = start + timedelta(hours=1)
            if end < start:
                raise ValueError("the event ends before it starts")
            event["start"] = start.isoformat(timespec="seconds")
            event["end"] = end.isoformat(timespec="seconds")
    event["allDay"] = bool(event.get("allDay"))
    if "alarms" in fields:
        alarms = fields["alarms"]
        if alarms is None:
            event["alarms"] = None
        else:
            if not isinstance(alarms, (list, tuple)):
                raise ValueError('"alarms" is a list of minutes before the start')
            event["alarms"] = sorted({int(a) for a in alarms}, reverse=True)
    if "attendees" in fields and fields["attendees"] is not None:
        event["attendees"] = people(fields["attendees"], event.get("attendees"))
    if "organizer" in fields:
        event["organizer"] = fields["organizer"] or None
    if fields.get("sequence") is not None:
        event["sequence"] = int(fields["sequence"])
    # What she knows of the matter (app/matters.py): whether it matters to the owner, whether its date is his.
    for key in ("importance", "importanceAskedAt", "dateKind", "dateConfirmed", "dateSource", "dateAskedAt"):
        if key in fields and fields[key] is not None:
            event[key] = fields[key]
    event.setdefault("attendees", [])
    event.setdefault("organizer", None)
    event.setdefault("alarms", None)
    event.setdefault("rrule", "")
    event.setdefault("location", "")
    event.setdefault("description", "")
    event.setdefault("source", "dialogue")
    event.setdefault("sourceRef", "")
    event.setdefault("exdates", [])
    if event["rrule"]:
        _rule(event)   # must parse
    return event


# --- recurrence and windows -------------------------------------------------------------------------------------------

def _rule(event: dict[str, Any]):
    from dateutil.rrule import rrulestr
    text = str(event["rrule"]).strip()
    text = text[6:] if text.upper().startswith("RRULE:") else text
    start = parse_moment(event["start"])
    if isinstance(start, datetime):
        dtstart = _as_local(start).replace(tzinfo=None)
        # UNTIL is written in UTC; the rule is walked in local time, so it is brought there
        text = re.sub(r"(?i)UNTIL=(\d{8}T\d{6})Z",
                      lambda m: "UNTIL=" + datetime.strptime(m.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
                      .astimezone().strftime("%Y%m%dT%H%M%S"), text)
    else:
        dtstart = datetime.combine(start, dtime.min)
    try:
        return rrulestr(text, dtstart=dtstart)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f'"{text}" is not a usable recurrence rule ({exc})') from exc


def _span(event: dict[str, Any]) -> timedelta:
    start, end = parse_moment(event["start"]), parse_moment(event["end"])
    if event.get("allDay"):
        return (end - start) + timedelta(days=1)
    return end - start


def _occurrence(event: dict[str, Any], first: datetime) -> dict[str, Any]:
    """One occurrence of the event beginning at `first` (a naive-local moment for an all-day event, else aware local)."""
    all_day = bool(event.get("allDay"))
    span = _span(event)
    if all_day:
        first_day = first.date()
        last_day = (first + span - timedelta(days=1)).date()
        start, end = first_day.isoformat(), last_day.isoformat()
        key = first_day.isoformat()
    else:
        start = first.isoformat(timespec="seconds")
        end = (first + span).isoformat(timespec="seconds")
        key = start
    return {"id": event["id"], "occurrence": key, "title": event["title"], "start": start, "end": end, "allDay": all_day,
            "location": event.get("location") or "", "description": event.get("description") or "",
            "recurring": bool(event.get("rrule")), "rrule": event.get("rrule") or "", "alarms": event.get("alarms"),
            "source": event.get("source") or "", "remote": event.get("remote"), "attendees": event.get("attendees") or [],
            "organizer": event.get("organizer"), "myStatus": event.get("myStatus") or "",
            "tentative": event.get("dateConfirmed") is False, "machine": event.get("machine") or ""}


def _to_local_aware(moment: datetime | date, end_of_day: bool = False) -> datetime:
    if isinstance(moment, datetime):
        return moment if moment.tzinfo else moment.astimezone()
    return datetime.combine(moment, dtime.max if end_of_day else dtime.min).astimezone()


def occurrences_of(event: dict[str, Any], window_start: datetime, window_end: datetime) -> list[dict[str, Any]]:
    """The occurrences of one event that touch [window_start, window_end)."""
    span = _span(event)
    all_day = bool(event.get("allDay"))
    exdates = set(event.get("exdates") or [])
    out: list[dict[str, Any]] = []
    if not event.get("rrule"):
        first = _start_dt(event)
        starts = [first]
    else:
        rule = _rule(event)
        lo = (window_start - span).astimezone().replace(tzinfo=None)
        hi = window_end.astimezone().replace(tzinfo=None)
        starts = []
        for naive in rule.between(lo, hi, inc=True):
            if len(starts) >= MAX_OCCURRENCES:
                break
            starts.append(naive if all_day else naive.astimezone())
    for first in starts:
        occ = _occurrence(event, first if not all_day else first.replace(tzinfo=None))
        if occ["occurrence"] in exdates or occ["occurrence"][:10] in exdates:
            continue
        occ_start = _to_local_aware(parse_moment(occ["start"]))
        occ_end = _to_local_aware(parse_moment(occ["end"]), end_of_day=all_day) if all_day else _to_local_aware(parse_moment(occ["end"]))
        if occ_end >= window_start and occ_start < window_end:
            out.append(occ)
    return out


def expand(workspace_dir: str, window_start: datetime, window_end: datetime, query: str = "") -> list[dict[str, Any]]:
    """Every occurrence in the window, in time order. `query`: a word that must be in the title, place or description."""
    window_start, window_end = _to_local_aware(window_start), _to_local_aware(window_end)
    needle = query.strip().lower()
    out: list[dict[str, Any]] = []
    with _lock:
        events = _load(workspace_dir)
    for event in events:
        if needle and needle not in " ".join(str(event.get(k) or "") for k in ("title", "location", "description")).lower():
            continue
        try:
            out += occurrences_of(event, window_start, window_end)
        except (ValueError, KeyError):
            continue   # one damaged record never hides the others
    out.sort(key=lambda o: (_to_local_aware(parse_moment(o["start"])), o["title"]))
    return out


def get(workspace_dir: str, event_id: str) -> dict[str, Any] | None:
    with _lock:
        return next((dict(e) for e in _load(workspace_dir) if e["id"] == event_id), None)


def all_events(workspace_dir: str) -> list[dict[str, Any]]:
    with _lock:
        return _load(workspace_dir)


def has_any(workspace_dir: str) -> bool:
    return bool(all_events(workspace_dir))


# --- changes ----------------------------------------------------------------------------------------------------------

_WORD = re.compile(r"\w+", re.UNICODE)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 2}


def similar_title(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return a.strip().lower() == b.strip().lower()
    return len(wa & wb) / len(wa | wb) >= 0.5


def find_same(workspace_dir: str, event: dict[str, Any]) -> dict[str, Any] | None:
    """An event already stored that is this very one: the same source key, or the same start with a like title."""
    with _lock:
        stored = _load(workspace_dir)
    ref = event.get("sourceRef")
    if ref:
        for other in stored:
            if other.get("sourceRef") == ref and other.get("source") == event.get("source"):
                return other
    try:
        start = _start_dt(event)
    except (ValueError, KeyError):
        return None
    for other in stored:
        if other.get("rrule") or bool(other.get("allDay")) != bool(event.get("allDay")):
            continue
        try:
            if abs((_start_dt(other) - start).total_seconds()) <= (0 if event.get("allDay") else 30 * 60) \
                    and similar_title(other["title"], event["title"]):
                return other
        except (ValueError, KeyError):
            continue
    return None


def _stems(text: str) -> set[str]:
    return {w[:4] for w in _words(text) if len(w) > 3 and not w.isdigit()}


def _found_by_itself(events: list[dict[str, Any]], event: dict[str, Any]) -> dict[str, Any] | None:
    """The event the background reading stored from the very words that are now being added deliberately: marked
    "auto", about the same time, with a word in common ("Мише к психологу" / "Отвести Мишу к психологу")."""
    start = _start_dt(event)
    for other in events:
        if other.get("auto") and not other.get("rrule") and bool(other.get("allDay")) == bool(event.get("allDay")) \
                and abs((_start_dt(other) - start).total_seconds()) <= (0 if event.get("allDay") else 30 * 60) \
                and _stems(other["title"]) & _stems(event["title"]):
            return other
    return None


def add(workspace_dir: str, fields: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Stores a new event; returns (event, created). The same event stored already comes back as it is, created False.
    Raises ValueError for a bad field."""
    event = normalize(fields)
    with _lock:
        if not fields.get("auto"):
            events = _load(workspace_dir)
            kept = _found_by_itself(events, event)
            if kept is not None:   # the deliberate words and times replace the ones read in the background
                kept.update({k: v for k, v in event.items() if v not in (None, "", []) and k != "source"})
                kept.pop("auto", None)
                kept["updatedAt"] = _now_iso()
                _save(workspace_dir, events)
                return kept, False
        same = find_same(workspace_dir, event)
        if same is not None:
            return same, False
        event["id"] = uuid.uuid4().hex
        event["createdAt"] = event["updatedAt"] = _now_iso()
        for key in ("remote", "sent", "auto"):
            if fields.get(key):
                event[key] = fields[key]
        events = _load(workspace_dir)
        events.append(event)
        _save(workspace_dir, events)
    return event, True


def mark(workspace_dir: str, event_id: str, **values: Any) -> dict[str, Any] | None:
    """Sets bookkeeping fields (uid, sent, myStatus, a participant's answer) as they are."""
    with _lock:
        events = _load(workspace_dir)
        for event in events:
            if event["id"] == event_id:
                event.update(values)
                event["updatedAt"] = _now_iso()
                _save(workspace_dir, events)
                return dict(event)
    return None


def update(workspace_dir: str, event_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    """Changes the fields given; None when there is no such event. Raises ValueError for a bad field."""
    with _lock:
        events = _load(workspace_dir)
        for index, old in enumerate(events):
            if old["id"] != event_id:
                continue
            new = normalize(fields, old)
            new["id"], new["createdAt"], new["updatedAt"] = old["id"], old.get("createdAt"), _now_iso()
            if old.get("remote"):
                new["remote"] = old["remote"]
            if "rrule" in fields and (fields["rrule"] or "") != (old.get("rrule") or ""):
                new["exdates"] = []
            events[index] = new
            _save(workspace_dir, events)
            return new
    return None


def delete(workspace_dir: str, event_id: str, occurrence: str = "") -> dict[str, Any] | None:
    """Deletes an event, or only the one occurrence `occurrence` of a recurring one. Returns the event as it was; None
    when there is none."""
    with _lock:
        events = _load(workspace_dir)
        for index, old in enumerate(events):
            if old["id"] != event_id:
                continue
            if occurrence and old.get("rrule"):
                old = dict(old)
                old["exdates"] = sorted(set(old.get("exdates") or []) | {occurrence})
                events[index] = old
            else:
                events.pop(index)
            _save(workspace_dir, events)
            return old
    return None


# --- invitations and the owner's CalDAV, in -----------------------------------------------------------------------------

def _from_watch_event(event: dict[str, Any], source: str, ref: str | None = None) -> dict[str, Any]:
    """The fields of a stored event for an event read from a calendar file (app/calendar_watch.events_from_ics)."""
    start, end = event["start"], event["end"]
    all_day = bool(event["allDay"])
    fields: dict[str, Any] = {"title": event["summary"], "location": event.get("location") or "", "allDay": all_day,
                              "source": source, "sourceRef": ref if ref is not None else f"{event['uid']}|{event['rid']}"}
    if event.get("attendees"):
        fields["attendees"] = [a for a in event["attendees"] if _ADDRESS.match(str(a.get("email") or ""))]
        fields["organizer"] = event.get("organizer")
    if all_day:
        last = end - timedelta(days=1) if isinstance(end, date) and not isinstance(end, datetime) and end > start else start
        fields["start"], fields["end"] = start.isoformat(), last.isoformat()
    else:
        fields["start"] = start.isoformat(timespec="seconds")
        fields["end"] = (end if isinstance(end, datetime) else start).isoformat(timespec="seconds")
        if event.get("alarms"):
            fields["alarms"] = sorted({max(0, round((start - a).total_seconds() / 60)) for a in event["alarms"]}, reverse=True)
    return fields


def mirror(workspace_dir: str, account: str, events: list[dict[str, Any]], window_start: datetime,
           window_end: datetime) -> dict[str, int]:
    """The owner's CalDAV events (read for the window) brought into the calendar: new ones stored, changed ones
    changed, ones gone from the server removed. Returns counts."""
    source = f"caldav:{account}"
    counts = {"added": 0, "changed": 0, "removed": 0}
    seen: set[str] = set()
    with _lock:
        stored = _load(workspace_dir)
        by_ref = {e["sourceRef"]: e for e in stored if e.get("source") == source and e.get("sourceRef")}
        for event in events:
            fields = _from_watch_event(event, source)
            try:
                fresh = normalize(fields)
            except ValueError:
                continue
            ref = fields["sourceRef"]
            seen.add(ref)
            fresh["remote"] = {"account": account, "uid": event["uid"], "rid": event["rid"], "calendar": event.get("calendar") or ""}
            old = by_ref.get(ref)
            if old is None:
                fresh["id"] = uuid.uuid4().hex
                fresh["createdAt"] = fresh["updatedAt"] = _now_iso()
                stored.append(fresh)
                counts["added"] += 1
                continue
            keys = ("title", "start", "end", "allDay", "location", "alarms", "attendees", "organizer")
            if any(old.get(k) != fresh.get(k) for k in keys):
                old.update({k: fresh[k] for k in keys})
                old["remote"] = fresh["remote"]
                old["updatedAt"] = _now_iso()
                counts["changed"] += 1
        kept = []
        for event in stored:
            if event.get("source") == source and event.get("sourceRef") not in seen:
                try:
                    inside = window_start <= _start_dt(event) < window_end
                except (ValueError, KeyError):
                    inside = False
                if inside:
                    counts["removed"] += 1
                    continue
            kept.append(event)
        if any(counts.values()):
            _save(workspace_dir, kept)
    return counts


def find_by_uid(workspace_dir: str, uid: str) -> dict[str, Any] | None:
    if not uid:
        return None
    with _lock:
        return next((dict(e) for e in _load(workspace_dir) if e.get("uid") == uid
                     or (e.get("source") == "invitation" and str(e.get("sourceRef") or "").split("|")[0] == uid)), None)


def import_invitation(workspace_dir: str, method: str, events: list[dict[str, Any]], mailbox: str = "",
                      owner_addresses: set[str] | None = None, sender: str = "") -> dict[str, int]:
    """An invitation file (events as app/calendar_watch.events_from_ics reads them).

    REQUEST   somebody invites the owner: stored, or changed when sent again; one already over is not stored.
    CANCEL    the invitation is called off: removed.
    REPLY     a participant of the owner's own event answers: the answer is noted. When `sender` is given, only the
              sender's own answer counts.
    A published or exported calendar is not an invitation and changes nothing -- the model reads it and decides."""
    method = (method or "").upper()
    counts = {"added": 0, "changed": 0, "removed": 0, "answers": 0}
    if method not in ("REQUEST", "CANCEL", "REPLY"):
        return counts
    mine = {a.lower() for a in owner_addresses or set()}
    now = datetime.now().astimezone()
    for event in events:
        uid = event["uid"]
        stored = find_by_uid(workspace_dir, uid)
        if method == "REPLY":
            if not stored:
                continue
            answers = {str(a.get("email") or "").lower(): str(a.get("status") or "").lower() for a in event.get("attendees") or []}
            attendees = [dict(a) for a in stored.get("attendees") or []]
            changed = False
            for person in attendees:
                address = person["email"].lower()
                status = answers.get(address)
                if status in STATUSES and (not sender or address in sender.lower()) and person["status"] != status:
                    person["status"] = status
                    changed = True
            if changed:
                mark(workspace_dir, stored["id"], attendees=attendees)
                counts["answers"] += 1
            continue
        organizer = event.get("organizer") or {}
        if str(organizer.get("email") or "").lower() in mine:
            continue   # the owner's own invitation, seen again
        if method == "CANCEL":
            if stored and delete(workspace_dir, stored["id"]):
                counts["removed"] += 1
            continue
        if _to_local_aware(event["end"], end_of_day=True) < now:
            continue
        fields = _from_watch_event(event, "invitation", f"{uid}|{event.get('rid') or ''}")
        fields.update({"uid": uid, "organizer": event.get("organizer"), "sequence": event.get("sequence") or 0,
                       "mailbox": mailbox or (stored or {}).get("mailbox") or "", "rrule": event.get("rrule") or ""})
        own = next((a for a in event.get("attendees") or [] if str(a.get("email") or "").lower() in mine), None)
        newer = stored is None or int(event.get("sequence") or 0) > int(stored.get("sequence") or 0)
        fields["myStatus"] = (str((own or {}).get("status") or "").lower() or "needs-action") if newer else stored.get("myStatus") or ""
        try:
            if stored:
                update(workspace_dir, stored["id"], fields)
                counts["changed"] += 1
            else:
                _event, created = add(workspace_dir, fields)
                counts["added"] += 1 if created else 0
        except ValueError:
            continue
    return counts


# --- what the watch reads ---------------------------------------------------------------------------------------------

def to_watch_events(workspace_dir: str, window_start: datetime, window_end: datetime) -> list[dict[str, Any]]:
    """The occurrences in the window in the shape app/calendar_watch works on (as events_from_ics returns them)."""
    out = []
    for occ in expand(workspace_dir, window_start, window_end):
        start = parse_moment(occ["start"])
        end = parse_moment(occ["end"])
        if occ["allDay"]:
            start_v, end_v = start, end + timedelta(days=1)
        else:
            start_v, end_v = _as_local(start), _as_local(end)
        alarms = occ["alarms"]
        out.append({"uid": occ["id"], "rid": occ["occurrence"] if occ["recurring"] else "", "summary": occ["title"],
                    "location": occ["location"], "start": start_v, "end": end_v, "allDay": occ["allDay"],
                    "alarms": [start_v - timedelta(minutes=m) for m in alarms] if alarms and isinstance(start_v, datetime) else [],
                    "noReminder": alarms == [], "calendar": "", "account": "owner", "tentative": bool(occ.get("tentative")),
                    "machine": occ.get("machine") or ""})
    return out
