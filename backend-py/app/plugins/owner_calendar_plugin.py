"""owner_calendar -- the owner's calendar, which Caroline keeps (owner's order, 2026-12-09). Storage and rules are in
app/user_calendar.py; the page the owner looks at is /calendar (app/user_calendar_api.py).

  owner_calendar_events   what is on in a time range
  owner_calendar_add      add an event (told in the dialogue, found in a letter, ...)
  owner_calendar_update   change one
  owner_calendar_delete   delete one, or one day of a recurring one
  owner_calendar_open     show the calendar page to the owner in the browser
  owner_calendar_invite   write the letter that invites participants, tells them of a change or calls the event off
  owner_calendar_respond  write the owner's answer to somebody else's invitation

These are the OWNER'S events. Her own (reminders and tasks she sets for herself, her own CalDAV account) are not here.
An event that is a mirror of the owner's CalDAV calendar is changed on the server too. Events made here stay in Caroline's calendar."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any

from app.context_cap import cap_count
from app.logging_setup import log_event
from app.plugins.loader import Plugin, PluginTool
from app.workspace_dir import WORKSPACE_DIR
from app import invitations, user_calendar
from app.plugins.sw_api import SwApiError

_EVENT_ARGS = {
    "title": str, "start": str, "end": str | None, "durationMinutes": int | None, "tzid": str | None,
    "allDay": bool | None, "location": str | None, "description": str | None, "rrule": str | None,
    "remindMinutes": list | None, "participants": list | None, "time_from": str | None,
}

_EVENT_HELP = (
    "`start`/`end` ISO 8601; with `tzid` (an IANA zone like \"Europe/Moscow\") a time without an offset is read in that "
    "zone, else in the owner's local zone. No `end`: `durationMinutes`, else one hour. `allDay`: a whole-day event "
    "(dates only), `end` being its last day. `rrule`: RFC 5545 recurrence (\"FREQ=WEEKLY;BYDAY=MO\"). `remindMinutes`: "
    "when to tell the owner, in minutes before the start (a reminder at the very time: [0]; none: []); left out, the "
    "owner's default. `participants`: the e-mail addresses (or \"Name <address>\") of the people taking part -- the "
    "whole list; adding them sends nothing (owner_calendar_invite does the inviting)."
)


def _line(occ: dict[str, Any]) -> dict[str, Any]:
    keep = ("id", "occurrence", "title", "start", "end", "allDay", "location", "description", "recurring", "rrule", "source",
            "attendees", "organizer", "myStatus")
    return {k: occ[k] for k in keep if occ.get(k) not in (None, "", False) or k in ("id", "title", "start", "end")}


def _fields(args: dict[str, Any]) -> dict[str, Any]:
    fields = {k: args[k] for k in ("title", "start", "end", "durationMinutes", "tzid", "allDay", "location", "description", "rrule")
              if k in args and args[k] is not None}
    if args.get("participants") is not None:
        fields["attendees"] = args["participants"]
    if args.get("remindMinutes") is not None:
        fields["alarms"] = args["remindMinutes"]
    return fields


async def owner_calendar_events(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    try:
        start = user_calendar.parse_moment(args["start"])
        end = user_calendar.parse_moment(args["end"])
    except (KeyError, ValueError) as exc:
        return {"text": f'owner_calendar_events needs "start" and "end" (ISO 8601): {exc}', "is_error": True}
    if not isinstance(start, datetime):
        start = datetime.combine(start, datetime.min.time()).astimezone()
    if not isinstance(end, datetime):
        end = datetime.combine(end, datetime.min.time()).astimezone() + timedelta(days=1)
    found = user_calendar.expand(WORKSPACE_DIR, start, end, str(args.get("query") or ""))
    found, cut = cap_count(found)
    if not found:
        return {"text": f"Nothing in the owner's calendar from {args['start']} to {args['end']}."}
    text = f"{len(found)} event(s) in the owner's calendar from {args['start']} to {args['end']}:\n" \
           + json.dumps([_line(o) for o in found], ensure_ascii=False, indent=1)
    return {"text": text + (f"\n[... {cut} more not shown; narrow the range ...]" if cut else "")}


def _untold(event: dict[str, Any]) -> str:
    """Who has not been told yet -- so that "invite them" and "tell them it moved" are not forgotten."""
    waiting = invitations.pending(WORKSPACE_DIR, event)
    parts = []
    if waiting["invite"]:
        parts.append(f"not invited yet: {', '.join(waiting['invite'])}")
    if waiting["update"]:
        parts.append(f"not told of the change: {', '.join(waiting['update'])}")
    if waiting["removed"]:
        parts.append(f"invited but no longer on the list: {', '.join(waiting['removed'])}")
    return f" Participants {'; '.join(parts)} (owner_calendar_invite writes the letter)." if parts else ""


async def owner_calendar_add(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    from app import matters
    from app.session_context import get_tab_id

    # Whether it matters to him and whether its date is his own word (matter.check, owner's orders 2026-12-27).
    time_from = str(args.get("time_from") or "").strip() or "her dialogue with the owner"
    note = str(args.get("title") or "") + (f" -- {args['description']}" if args.get("description") else "")
    checked = await matters.check(WORKSPACE_DIR, note, str(args.get("start") or ""), time_from, (get_tab_id() or "1").split("-bg-")[0])
    if checked and checked.get("dismissed"):
        return {"text": "Not added: the owner has said this matter does not matter to him. Do not take it up again."}
    try:
        event, created = user_calendar.add(WORKSPACE_DIR, {**_fields(args), "source": "dialogue",
                                                           **matters.fields_of(checked, time_from)})
    except (ValueError, TypeError) as exc:
        return {"text": f"The event was not added: {exc}", "is_error": True}
    log_event("plugin:owner_calendar", "event_added" if created else "event_already_there", id=event["id"], source=event.get("source"))
    if not created:
        return {"text": f"Already in the owner's calendar (id {event['id']}): {event['title']}, {event['start']}."}
    return {"text": f"Added to the owner's calendar (id {event['id']}): {event['title']}, {event['start']} - {event['end']}."
                    + _untold(event)}


async def _push_remote(old: dict[str, Any], new: dict[str, Any] | None) -> str:
    """The server side of a change to a mirrored CalDAV event; "" when done, else why not."""
    from app.plugins import calendar_plugin

    remote = old.get("remote") or {}
    uid = remote.get("uid")
    if not uid:
        return ""
    args = {"account": remote.get("account") or "owner", "calendar": remote.get("calendar") or None}
    if new is None:
        reply = await calendar_plugin.caldav_delete_event({**args, "uid": uid})
    else:
        if remote.get("rid") or new.get("rrule"):
            return "this is one occurrence of a recurring event on the server: change it in the calendar app that owns it"
        event = {"uid": uid, "title": new["title"], "location": new.get("location") or "", "allDay": new["allDay"],
                 "description": new.get("description") or ""}
        event["start"], event["end"] = new["start"], new["end"]   # an all-day event's end is its last day, as calendar_add_event takes it
        if new.get("alarms"):
            event["remindersMinutes"] = new["alarms"]
        if new.get("attendees") and new.get("organizer"):
            event["attendees"], event["organizer"] = new["attendees"], new["organizer"]
        elif new.get("attendees"):
            return "this CalDAV event names no organizer: add participants in the calendar app that owns it"
        reply = await calendar_plugin.caldav_add_event({**args, **event})
    return str(reply.get("text") or "") if reply.get("is_error") else ""


async def owner_calendar_update(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    event_id = str(args.get("id") or "").strip()
    old = user_calendar.get(WORKSPACE_DIR, event_id)
    if old is None:
        return {"text": f"No event with id {event_id} in the owner's calendar (owner_calendar_events lists them).", "is_error": True}
    try:
        new = user_calendar.update(WORKSPACE_DIR, event_id, _fields(args))
    except (ValueError, TypeError) as exc:
        return {"text": f"The event was not changed: {exc}", "is_error": True}
    problem = await _push_remote(old, new) if old.get("remote") and new else ""
    log_event("plugin:owner_calendar", "event_updated", id=event_id, remote_problem=problem[:120] or None)
    note = f" (not changed on the owner's CalDAV server: {problem})" if problem else ""
    return {"text": f"Changed (id {event_id}): {new['title']}, {new['start']} - {new['end']}{note}." + _untold(new)}


async def owner_calendar_delete(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    event_id = str(args.get("id") or "").strip()
    old = user_calendar.get(WORKSPACE_DIR, event_id)
    if old is None:
        return {"text": f"No event with id {event_id} in the owner's calendar.", "is_error": True}
    occurrence = str(args.get("occurrence") or "").strip()
    told = (old.get("sent") or {}).get("emails") or []
    if told and not occurrence and not args.get("withoutTelling") and not invitations.is_guest(WORKSPACE_DIR, old):
        return {"text": f"Not deleted: {', '.join(told)} were invited. Call them off first (owner_calendar_invite with "
                        "kind=cancel, then send that letter), or, if the owner does not want them told, call again with "
                        "withoutTelling=true.", "is_error": True}
    if old.get("remote") and not (occurrence and old.get("rrule")):
        problem = await _push_remote(old, None)
        if problem:
            return {"text": f"Not deleted: the owner's CalDAV server refused ({problem}).", "is_error": True}
    user_calendar.delete(WORKSPACE_DIR, event_id, occurrence)
    log_event("plugin:owner_calendar", "event_deleted", id=event_id, occurrence=occurrence or None)
    return {"text": f"Deleted {old['title']} ({old['start']})" + (f", only {occurrence}." if occurrence and old.get("rrule") else ".")}


def _draft_text(letter: dict[str, Any]) -> str:
    return ("The letter is written, NOT sent. It goes in the owner's name: show him the exact text and, once he approves, "
            "send it with email_send with exactly these arguments:\n"
            + json.dumps(invitations.send_args(letter), ensure_ascii=False, indent=1))


async def owner_calendar_invite(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    try:
        letter = await invitations.draft(
            WORKSPACE_DIR, str(args.get("id") or ""), str(args.get("kind") or "request"), sender=str(args.get("from") or ""),
            to=args.get("to") or None, lang=str(args.get("language") or "en"), tzid=str(args.get("tzid") or ""))
    except (ValueError, SwApiError) as exc:
        return {"text": f"The letter could not be written: {exc}", "is_error": True}
    return {"text": _draft_text(letter)}


async def owner_calendar_respond(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    try:
        letter = await invitations.draft(
            WORKSPACE_DIR, str(args.get("id") or ""), "reply", status=str(args.get("status") or "").lower(),
            sender=str(args.get("from") or ""), lang=str(args.get("language") or "en"))
    except (ValueError, SwApiError) as exc:
        return {"text": f"The answer could not be written: {exc}", "is_error": True}
    return {"text": _draft_text(letter)}


async def owner_calendar_open(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    from app import user_calendar_api

    day = str(args.get("date") or "").strip()
    view = str(args.get("view") or "").strip()
    try:
        url = user_calendar_api.page_url(day, view)
        opened = await asyncio.to_thread(user_calendar_api.open_page, url)
    except ValueError as exc:
        return {"text": str(exc), "is_error": True}
    log_event("plugin:owner_calendar", "page_opened", url=url, opened=opened)
    if not opened:
        return {"text": f"The browser could not be opened from here. The calendar page is {url}", "is_error": True}
    return {"text": "The owner's calendar is open in the browser."}


_USAGE = (
    "The owner's calendar is yours to keep, and it is the one place where the owner's own events live: appointments, "
    "meetings, calls, deadlines, flights, birthdays, things he asks to be reminded of, whatever way you learn of them "
    "(he tells you, a letter, a message, an invitation file, his CalDAV calendar -- those you do not need to copy: they "
    "come in by themselves, and a letter or message with a dated event is added by itself). Add what you learn of with "
    "owner_calendar_add, change it with owner_calendar_update, remove it with owner_calendar_delete; look with "
    "owner_calendar_events BEFORE answering anything about his schedule or free time; show the page with "
    "owner_calendar_open when he wants to see or edit it himself. A reminder the owner asks for ('remind me at 5 to "
    "call') is an event with a reminder (remindMinutes [0] for the very time), not a schedule_reminder. Your own "
    "reminders and tasks (schedule_reminder, your own CalDAV account) are your own business and never go here.\n"
    "Participants: put them on the event (participants), then owner_calendar_invite writes the letter with the "
    "invitation file -- kind=request to invite or to tell of a change, kind=cancel to call it off. When he is invited "
    "himself, owner_calendar_respond writes his answer. Neither sends anything: the letter goes out with email_send, "
    "in his name, after he has seen its exact text and approved. Invitations and answers that come by mail reach the "
    "calendar by themselves."
)

PLUGIN = Plugin(
    name="owner_calendar",
    description="The owner's calendar: his own schedule, kept by you",
    # Directly callable: inside a tool group the older CalDAV tools ("calendar") were picked instead, and the owner was
    # told his events could not be added without a CalDAV password (2026-12-10).
    always_loaded=True,
    usage_instructions=_USAGE,
    tools=[
        PluginTool("owner_calendar_events",
                   "What is in the owner's calendar from `start` to `end` (ISO 8601), recurring events expanded; each has an "
                   "`id` and, for a recurring one, the `occurrence` day. `query`: a word that must be in the title, place "
                   "or notes.",
                   {"start": str, "end": str, "query": str | None}, owner_calendar_events),
        PluginTool("owner_calendar_add",
                   "Adds an event to the owner's calendar -- whatever he asks to put on his schedule goes here, and only here; "
                   "nothing has to be connected. The same event twice is stored once. " + _EVENT_HELP,
                   _EVENT_ARGS, owner_calendar_add),
        PluginTool("owner_calendar_update",
                   "Changes an event of the owner's calendar by its `id`: only the fields you pass change. " + _EVENT_HELP,
                   {"id": str, **{k: v for k, v in _EVENT_ARGS.items() if k != "title"}, "title": str | None}, owner_calendar_update),
        PluginTool("owner_calendar_delete",
                   "Deletes an event of the owner's calendar by its `id`; for a recurring event `occurrence` (the day, from "
                   "owner_calendar_events) deletes only that one.",
                   {"id": str, "occurrence": str | None, "withoutTelling": bool | None}, owner_calendar_delete),
        PluginTool("owner_calendar_invite",
                   "Writes (does not send) the letter to the participants of the owner's event `id`: `kind` \"request\" "
                   "(invite, or tell of a change) or \"cancel\". `from`: which of his mailboxes. `to`: only these "
                   "participants. `language`: \"en\" or \"ru\", the language of the letter. `tzid`: the IANA zone of a "
                   "recurring event that has none. Returns the email_send arguments.",
                   {"id": str, "kind": str | None, "from": str | None, "to": list | None, "language": str | None,
                    "tzid": str | None}, owner_calendar_invite),
        PluginTool("owner_calendar_respond",
                   "Writes (does not send) the owner's answer to an invitation in his calendar: `status` \"accepted\", "
                   "\"tentative\" or \"declined\". Returns the email_send arguments.",
                   {"id": str, "status": str, "from": str | None, "language": str | None}, owner_calendar_respond),
        PluginTool("owner_calendar_open",
                   "Shows the owner's calendar page in the browser (day, week, month and agenda views, adding, moving and editing by hand). "
                   "`date` (YYYY-MM-DD) and `view` (\"day\", \"week\", \"month\" or \"agenda\") are where it opens.",
                   {"date": str | None, "view": str | None}, owner_calendar_open),
    ],
)
