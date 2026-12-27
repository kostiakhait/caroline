"""The owner's calendar page and its API (owner's order, 2026-12-09): /calendar is served by the backend itself, so
the page and its API share one origin (same as /wizard); the page is shown to the owner in his browser
(owner_calendar_open). Storage and rules: app/user_calendar.py. An edit or delete of an event that mirrors his CalDAV
calendar goes to the server too (app/plugins/owner_calendar_plugin.py)."""

from __future__ import annotations

import os
import re
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse, Response

from app import invitations, user_calendar
from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR

router = APIRouter()
_PAGE = Path(__file__).parent / "assets" / "calendar.html"
_FIELDS = ("title", "start", "end", "tzid", "allDay", "location", "description", "rrule", "alarms", "attendees")


def _port() -> int:
    return int(os.environ.get("CAROLINE_PORT", "48765"))


def page_url(day: str = "", view: str = "") -> str:
    """The address of the calendar page, opening at `day` (YYYY-MM-DD) in `view` (day|week|month|agenda)."""
    url = f"http://127.0.0.1:{_port()}/calendar"
    query = []
    if day:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError('"date" must be YYYY-MM-DD')
        query.append(f"date={day}")
    if view:
        if view not in ("day", "week", "month", "agenda"):
            raise ValueError('"view" must be day, week, month or agenda')
        query.append(f"view={view}")
    return url + ("?" + "&".join(query) if query else "")


def open_page(url: str) -> bool:
    return bool(webbrowser.open(url))


@router.get("/calendar")
async def get_calendar_page() -> Response:
    try:
        html = _PAGE.read_text(encoding="utf-8")
    except OSError:
        return Response("calendar page missing", status_code=404, media_type="text/plain")
    return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})


def _fields(body: dict[str, Any]) -> dict[str, Any]:
    return {k: body[k] for k in _FIELDS if k in body}


@router.get("/api/user-calendar/events")
async def get_events(start: str, end: str, query: str = "") -> JSONResponse:
    try:
        first, last = user_calendar.parse_moment(start), user_calendar.parse_moment(end)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    first = first if isinstance(first, datetime) else datetime.combine(first, datetime.min.time()).astimezone()
    last = last if isinstance(last, datetime) else datetime.combine(last, datetime.min.time()).astimezone()
    return JSONResponse({"ok": True, "events": user_calendar.expand(WORKSPACE_DIR, first, last, query)})


@router.get("/api/user-calendar/events/{event_id}")
async def get_event(event_id: str) -> JSONResponse:
    event = user_calendar.get(WORKSPACE_DIR, event_id)
    if event is None:
        return JSONResponse({"ok": False, "error": "no such event"}, status_code=404)
    return JSONResponse({"ok": True, "event": event, **_people_state(event)})


def _people_state(event: dict[str, Any]) -> dict[str, Any]:
    """What the page shows about participants: is it his invitation to answer, who has not been told, from where to write."""
    return {"guest": invitations.is_guest(WORKSPACE_DIR, event), "pending": invitations.pending(WORKSPACE_DIR, event),
            "told": (event.get("sent") or {}).get("emails") or [], "mailboxes": invitations.owner_mailboxes(WORKSPACE_DIR)}


@router.post("/api/user-calendar/events/{event_id}/letter")
async def post_letter(event_id: str, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Writes the invitation, cancellation or answer so that the owner sees it before it goes."""
    try:
        letter = await invitations.draft(
            WORKSPACE_DIR, event_id, str(body.get("kind") or ""), sender=str(body.get("from") or ""),
            status=str(body.get("status") or ""), to=body.get("to") or None, lang=str(body.get("lang") or "en"),
            tzid=str(body.get("tzid") or ""))
    except Exception as exc:  # noqa: BLE001 -- said on the page
        log_event("engine", "user_calendar_letter_failed", id=event_id, error=str(exc)[:200])
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "letter": letter})


async def _send(args: dict[str, Any]) -> dict[str, Any]:
    from app.plugins import email_plugin
    return await email_plugin.email_send(args, None)


@router.post("/api/user-calendar/send")
async def post_send(body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Sends the letter the owner has just read on the page and pressed Send under -- exactly that one."""
    letter = invitations.letter_of(WORKSPACE_DIR, str(body.get("path") or ""))
    if letter is None:
        return JSONResponse({"ok": False, "error": "no such letter"}, status_code=404)
    try:
        reply = await _send(invitations.send_args(letter))
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "user_calendar_send_failed", id=letter["eventId"], error=str(exc)[:200])
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)
    if reply.get("is_error"):
        return JSONResponse({"ok": False, "error": reply.get("text")}, status_code=502)
    log_event("engine", "user_calendar_page_sent", id=letter["eventId"], kind=letter["kind"], to=len(letter["to"]))
    return JSONResponse({"ok": True})


@router.post("/api/user-calendar/events")
async def post_event(body: dict[str, Any] = Body(...)) -> JSONResponse:
    try:
        from app import matters

        # The owner put it there himself: it matters to him and its date is his (app/matters.py).
        event, created = user_calendar.add(WORKSPACE_DIR, matters.owners_own({**_fields(body), "source": "page"}))
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    log_event("engine", "user_calendar_page_add", id=event["id"], created=created)
    return JSONResponse({"ok": True, "event": event, "created": created, **_people_state(event)})


@router.put("/api/user-calendar/events/{event_id}")
async def put_event(event_id: str, body: dict[str, Any] = Body(...)) -> JSONResponse:
    from app.plugins import owner_calendar_plugin as plugin

    old = user_calendar.get(WORKSPACE_DIR, event_id)
    if old is None:
        return JSONResponse({"ok": False, "error": "no such event"}, status_code=404)
    fields = _fields(body)
    answer = str(body.get("answer") or "")
    if answer:   # the owner's answer to an invitation kept on a CalDAV server: his own PARTSTAT there
        mine = {a.lower() for a in invitations.owner_mailboxes(WORKSPACE_DIR)}
        if not old.get("remote") or answer not in user_calendar.STATUSES or not any(p["email"].lower() in mine for p in old.get("attendees") or []):
            return JSONResponse({"ok": False, "error": "this invitation cannot be answered from here"}, status_code=400)
        fields["attendees"] = [{**p, "status": answer} if p["email"].lower() in mine else p for p in old["attendees"]]
        fields["myStatus"] = answer
    try:
        new = user_calendar.update(WORKSPACE_DIR, event_id, fields)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    problem = await plugin._push_remote(old, new) if old.get("remote") and new else ""
    log_event("engine", "user_calendar_page_update", id=event_id, remote_problem=problem[:120] or None)
    return JSONResponse({"ok": True, "event": new, "warning": f"not changed on the CalDAV server: {problem}" if problem else "",
                         **_people_state(new)})


@router.delete("/api/user-calendar/events/{event_id}")
async def delete_event(event_id: str, occurrence: str = "") -> JSONResponse:
    from app.plugins import owner_calendar_plugin as plugin

    old = user_calendar.get(WORKSPACE_DIR, event_id)
    if old is None:
        return JSONResponse({"ok": False, "error": "no such event"}, status_code=404)
    if old.get("remote") and not (occurrence and old.get("rrule")):
        problem = await plugin._push_remote(old, None)
        if problem:
            return JSONResponse({"ok": False, "error": f"the CalDAV server refused: {problem}"}, status_code=502)
    user_calendar.delete(WORKSPACE_DIR, event_id, occurrence)
    log_event("engine", "user_calendar_page_delete", id=event_id, occurrence=occurrence or None)
    return JSONResponse({"ok": True})
