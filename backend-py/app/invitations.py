"""Participants of the owner's events: the invitations, cancellations and answers that go by mail (2026-12-09).

Nothing here sends. `draft()` writes the letter -- from which mailbox, to whom, what it says, with the .ics file the
server makes (misc:addCalendar) -- and the owner sees it before it goes: on the calendar page he presses Send under the
shown text, in the dialogue she shows it and sends it with email_send under the same approval as any letter in his name.
`on_sent()` (called by email_send) then notes in the event what the participants were told.

Incoming: `take_in()` applies an invitation file to the calendar, `read_letter()` does it for every calendar attachment
of a letter, so that answers and invitations arrive by themselves."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app import user_calendar
from app.logging_setup import log_event

KINDS = ("request", "cancel", "reply")
ICS_METHOD = {"request": "REQUEST", "cancel": "CANCEL", "reply": "REPLY"}
_WORDS = {
    "en": {"request": "Invitation", "update": "Updated invitation", "cancel": "Cancelled", "accepted": "Accepted",
           "tentative": "Tentative", "declined": "Declined", "when": "When", "where": "Where", "who": "Participants"},
    "ru": {"request": "Приглашение", "update": "Приглашение изменено", "cancel": "Отменено", "accepted": "Приду",
           "tentative": "Возможно, приду", "declined": "Не приду", "when": "Когда", "where": "Где", "who": "Участники"},
}


def _dir(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "calendar" / "invites"


def owner_mailboxes(workspace_dir: str) -> list[str]:
    from app import send_identity
    return [address for address, role in send_identity.email_roles(workspace_dir).items() if role == "owner"]


def is_guest(workspace_dir: str, event: dict[str, Any]) -> bool:
    """Whether the event is somebody else's invitation to the owner."""
    organizer = str((event.get("organizer") or {}).get("email") or "").lower()
    return bool(organizer) and organizer not in {a.lower() for a in owner_mailboxes(workspace_dir)}


def _print(event: dict[str, Any]) -> str:
    """What the participants care about: when it changes, they have not been told yet."""
    keys = ("title", "start", "end", "allDay", "location", "description", "rrule", "exdates")
    return hashlib.sha1(json.dumps([event.get(k) for k in keys], ensure_ascii=False).encode()).hexdigest()


def pending(workspace_dir: str, event: dict[str, Any]) -> dict[str, list[str]]:
    """What has not been sent yet: {"invite": addresses never invited, "update": invited ones, when the event changed
    since, "removed": invited ones no longer on the list}. For somebody else's invitation, or an event of a CalDAV
    server (it sends its own), nothing."""
    if is_guest(workspace_dir, event) or event.get("remote"):
        return {"invite": [], "update": [], "removed": []}
    sent = event.get("sent") or {}
    told = {a.lower() for a in sent.get("emails") or []}
    here = {p["email"].lower(): p["email"] for p in event.get("attendees") or []}
    changed = bool(told) and sent.get("print") != _print(event)
    return {"invite": [address for key, address in here.items() if key not in told],
            "update": [address for key, address in here.items() if key in told] if changed else [],
            "removed": [address for address in sent.get("emails") or [] if address.lower() not in here]}


def _when_text(event: dict[str, Any]) -> str:
    start, end = event["start"], event["end"]
    if event["allDay"]:
        return start if start == end else f"{start} - {end}"
    zone = event.get("tzid")
    if zone:   # the times are said in the zone that is named, whatever offset they are stored with
        start, end = (datetime.fromisoformat(v).astimezone(ZoneInfo(zone)).isoformat() for v in (start, end))
    else:
        zone = "UTC" + start[19:]
    same = start[:10] == end[:10]
    return f"{start[:10]} {start[11:16]} - {'' if same else end[:10] + ' '}{end[11:16]} ({zone})"


async def _make_ics(args: dict[str, Any]) -> dict[str, Any]:
    from app.plugins import calendar_plugin
    return await calendar_plugin._make_ics(args)


async def draft(workspace_dir: str, event_id: str, kind: str, *, sender: str = "", status: str = "",
                to: list[str] | None = None, lang: str = "en", tzid: str = "") -> dict[str, Any]:
    """The letter for one of the three things said to participants. Raises ValueError with what stands in the way."""
    event = user_calendar.get(workspace_dir, event_id)
    if event is None:
        raise ValueError("there is no such event in the calendar")
    if kind not in KINDS:
        raise ValueError(f'"kind" must be one of {", ".join(KINDS)}')
    if event.get("remote"):
        raise ValueError("this event is on a CalDAV server, which sends the invitations and answers itself")
    words = _WORDS["ru" if str(lang).lower().startswith("ru") else "en"]
    mine = {a.lower(): a for a in owner_mailboxes(workspace_dir)}
    organizer = event.get("organizer") or {}
    wanted = str(sender or event.get("mailbox") or organizer.get("email") or "").strip().lower()
    mailbox = mine.get(wanted) or next(iter(mine.values()), "")
    if not mailbox:
        raise ValueError("no mailbox of the owner is connected, so there is nothing to send from")
    if tzid and not event.get("tzid"):
        event = user_calendar.mark(workspace_dir, event_id, tzid=tzid)
    if event.get("rrule") and not event["allDay"] and not event.get("tzid"):
        raise ValueError("a recurring event needs its time zone (an IANA name, tzid) before people are invited to it")

    sent = event.get("sent") or {}
    sequence = int(event.get("sequence") or 0)
    if kind == "reply":
        if not is_guest(workspace_dir, event):
            raise ValueError("this is the owner's own event: there is no invitation to answer")
        if status not in ("accepted", "tentative", "declined"):
            raise ValueError('"status" must be accepted, tentative or declined')
        recipients = [organizer["email"]]
        attendees = [{"email": mailbox, "status": status}]
        head = words[status]
    else:
        if is_guest(workspace_dir, event):
            raise ValueError("this is somebody else's invitation: the owner can answer it, not invite to it")
        waiting = pending(workspace_dir, event)
        everyone = [p["email"] for p in event.get("attendees") or []]
        if kind == "request":
            recipients = to or (everyone if waiting["update"] or not waiting["invite"] else waiting["invite"])
            if not recipients:
                raise ValueError("the event has no participants")
            if sent and sent.get("print") != _print(event):
                sequence = int(sent.get("sequence") or 0) + 1
            head = words["update"] if waiting["update"] else words["request"]
            attendees = event.get("attendees") or []
        else:
            recipients = to or waiting["removed"] or list(sent.get("emails") or [])
            if not recipients:
                raise ValueError("nobody has been invited, so there is nothing to call off")
            sequence = int(sent.get("sequence") or sequence) + 1
            head = words["cancel"]
            attendees = [{"email": address} for address in recipients]
        organizer = {"email": mailbox}

    uid = event.get("uid") or f"{event_id}@caroline"
    made = await _make_ics({
        "title": event["title"], "start": event["start"], "end": event["end"], "allDay": event["allDay"],
        "location": event.get("location"), "description": event.get("description"), "rrule": event.get("rrule"),
        "exdates": event.get("exdates"), "tzid": None if event["allDay"] else event.get("tzid"),
        "organizer": organizer, "attendees": attendees, "uid": uid, "method": ICS_METHOD[kind], "sequence": sequence,
    })

    folder = _dir(workspace_dir)
    folder.mkdir(parents=True, exist_ok=True)
    tag = hashlib.sha1(json.dumps([recipients, status]).encode()).hexdigest()[:6]
    path = folder / f"{event_id[:12]}-{kind}-{sequence}-{tag}.ics"
    path.write_bytes(base64.b64decode(made["file"]["data"]))
    lines = [event["title"], f"{words['when']}: {_when_text(event)}"]
    if event.get("location"):
        lines.append(f"{words['where']}: {event['location']}")
    if kind != "reply":
        lines.append(f"{words['who']}: {', '.join(p['email'] for p in event.get('attendees') or [])}")
    if event.get("description") and kind == "request":
        lines += ["", event["description"]]
    letter = {"eventId": event_id, "kind": kind, "status": status, "uid": uid, "sequence": sequence, "print": _print(event),
              "address": mailbox, "to": recipients, "subject": f"{head}: {event['title']} ({_when_text(event)})",
              "text": "\n".join(lines), "path": str(path),
              "contentType": f"text/calendar; method={ICS_METHOD[kind]}; charset=utf-8"}
    path.with_suffix(".json").write_text(json.dumps(letter, ensure_ascii=False, indent=1), encoding="utf-8")
    return letter


def send_args(letter: dict[str, Any]) -> dict[str, Any]:
    """email_send's arguments for a drafted letter."""
    return {"address": letter["address"], "to": letter["to"], "subject": letter["subject"], "text": letter["text"],
            "attachments": [{"path": letter["path"], "filename": "invite.ics", "contentType": letter["contentType"]}]}


def letter_of(workspace_dir: str, path: str) -> dict[str, Any] | None:
    """The drafted letter an .ics file of ours belongs to."""
    if not path:
        return None
    try:
        file = Path(path).resolve()
        if file.parent != _dir(workspace_dir).resolve():
            return None
        return json.loads(file.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def on_sent(workspace_dir: str, attachments: list[dict[str, Any]] | None) -> None:
    """A letter with one of our invitation files went out: the event now says what its people were told."""
    for attachment in attachments or []:
        letter = letter_of(workspace_dir, str(attachment.get("path") or ""))
        event = user_calendar.get(workspace_dir, letter["eventId"]) if letter else None
        if not event:
            continue
        if letter["kind"] == "reply":
            user_calendar.mark(workspace_dir, event["id"], myStatus=letter["status"])
            continue
        sent = event.get("sent") or {}
        told = {a.lower(): a for a in sent.get("emails") or []}
        for address in letter["to"]:
            if letter["kind"] == "request":
                told[address.lower()] = address
            else:
                told.pop(address.lower(), None)
        user_calendar.mark(workspace_dir, event["id"], uid=letter["uid"], sequence=letter["sequence"],
                           sent={"emails": list(told.values()), "sequence": letter["sequence"], "print": letter["print"]})
        log_event("engine", "calendar_invitation_sent", id=event["id"], kind=letter["kind"], to=len(letter["to"]))


# --- incoming -----------------------------------------------------------------------------------------------------------

def take_in(workspace_dir: str, raw: bytes, method: str = "", mailbox: str = "", sender: str = "") -> str:
    """One calendar file applied to the owner's calendar; a line saying what changed, or ""."""
    from app import calendar_watch

    try:
        if not method:
            found = re.search(rb"(?mi)^METHOD:([A-Z]+)", raw)
            method = found.group(1).decode() if found else ""
        counts = user_calendar.import_invitation(workspace_dir, method, calendar_watch.events_from_ics(raw), mailbox,
                                                 set(owner_mailboxes(workspace_dir)), sender)
    except Exception as exc:  # noqa: BLE001 -- the letter itself still reads
        log_event("engine", "calendar_take_in_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return ""
    if not any(counts.values()):
        return ""
    log_event("engine", "calendar_take_in", method=method, mailbox=mailbox, **counts)
    labels = (("added", "added"), ("changed", "changed"), ("removed", "removed"), ("answers", "participant answer(s) noted"))
    return "\nPut into the owner's calendar by itself: " + ", ".join(f"{counts[k]} {label}" for k, label in labels if counts[k]) + "."


def _is_calendar(attachment: dict[str, Any]) -> bool:
    return str(attachment.get("contentType") or "").lower() in ("text/calendar", "application/ics") \
        or str(attachment.get("filename") or "").lower().endswith(".ics")


async def read_letter(workspace_dir: str, mailbox: str, message: dict[str, Any], download: Any) -> str:
    """The calendar attachments of a letter of the owner's mailbox, applied; `download(index)` returns the bytes.
    Letters of other mailboxes (hers) are not the owner's business."""
    if mailbox.lower() not in {a.lower() for a in owner_mailboxes(workspace_dir)}:
        return ""
    seen: set[str] = set()
    line = ""
    for attachment in message.get("attachments") or []:
        if not _is_calendar(attachment):
            continue
        try:
            raw = await download(attachment["index"])
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "calendar_attachment_unread", mailbox=mailbox, error=str(exc)[:200])
            continue
        digest = hashlib.sha1(raw).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        line = take_in(workspace_dir, raw, "", mailbox, str(message.get("from") or "")) or line
    return line
