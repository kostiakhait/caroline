"""reminder.extract -- does a message or a letter contain an event of the owner's life that belongs in his calendar?
(2026-11-20, owner's order: significant events must be found automatically in the correspondence and in his dialogue
with Caroline, and never missed -- a session with a therapist at 12:00 was not confirmed and not reminded. 2026-12-09:
they go into the owner's calendar, app/user_calendar.py, with their own start; the reminders come from the calendar.)

Judges only what the text says (an appointment, a deadline, a promise with a date, a call, a delivery, a payment due);
storing it, de-duplication against the calendar (reminder.advisor) are code in app/auto_reminders.py. Client-side only:
run through the local microagent ladder."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, List, Optional

from app.microagent_client import Microagent as M

REMINDER_EXTRACT = "reminder.extract"
MAX_ITEMS = 3

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An AI secretary reads what her owner wrote to her, and letters and messages that reached him. Decide whether the "
    "text below contains SIGNIFICANT dated things the owner must not miss, and for each give a reminder.\n"
    "Significant: an appointment or session (doctor, therapist, court, school meeting), a meeting or call with a time, "
    "a deadline (a form, a payment, a filing, a visa or biometrics date), a delivery or flight, something the owner "
    "promised to do by a date, something he told the secretary to remind him of, and anything AGREED in a "
    "correspondence about who takes, brings, collects or meets whom, where and when (a child handed over, a pickup, a "
    "visit) -- also when the agreement is spread over several letters. In a correspondence the newest letters win: remind "
    "only of what stands now, once per event, and say in the note what is still unanswered. A question that asks or "
    "checks a date (\"is the birthday on Sunday?\") is not an event by itself. NOT significant: newsletters, "
    "marketing, receipts, security codes, job alerts, general chatter, anything without a concrete date or time, "
    "anything already in the past; text the owner dictates as the content of a letter or message to somebody else, "
    "or lists as questions to put to them (it is to be sent, not to be reminded of, unless he also asks for a reminder).\n"
    "When the SOURCE is the owner's own message to the secretary, give an event ONLY when he asks to be reminded, or "
    "tells of his own future appointment, deadline or promise that the dialogue does not already settle. Never for: an "
    "order to do or check something now (urgently or not) -- she does it at once; words he quotes from the secretary's "
    "report or from the dialogue in order to answer them; a matter he says is done, sent, uploaded, paid, closed, "
    "cancelled or of no interest.\n"
    "NEVER significant, however short their term: one-time codes, sign-in, verification, confirmation or password-reset "
    "links, and anything else used within minutes or hours of arriving. If you still list such a thing, set "
    "\"one_time_credential\" to true.\n"
    "For each item give: \"note\" -- the event's title, in one clear sentence in the language of the text, "
    "with who/where/the link or phone if the text has it, WITHOUT the date and time words (no \"tomorrow at 12:30\": "
    "the calendar shows when), understandable by itself weeks later (names, not \"the "
    "birthday\" or \"the letter\"). The title is read by the OWNER: it names the event or what is due, and is never an "
    "order or request to the secretary (no \"check the status of ...\", \"inform the owner ...\"); \"start_iso\" -- when "
    "the event itself begins, with the UTC offset of the owner's time zone, and in the future; for a deadline or an "
    "event that has a date but no time, just the date YYYY-MM-DD and \"all_day\" true; \"end_iso\" -- when it ends, "
    "only if the text says (else an empty string); \"location\" -- the place or the link, else an empty string; "
    "\"remind_at_iso\" -- ONLY when the text or the owner asks for a reminder at a particular moment, with the UTC "
    "offset (else an empty string: the owner's usual reminders are used); \"event\" -- the event's own date and time "
    "in plain words.\n"
    "At most " + str(MAX_ITEMS) + " items; an empty list when nothing is significant (the usual case).\n\n"
    "NOW (the owner's local time): {now}\nSOURCE: {source}\n\n"
    "DIALOGUE BEFORE THE TEXT (only to understand it; never a source of reminders):\n---\n{context}\n---\n\n"
    "TEXT:\n---\n{text}\n---\n\n"
    'Reply with a JSON object: {{"reminders": [{{"note": "...", "start_iso": "...", "end_iso": "", "all_day": false, '
    '"location": "", "remind_at_iso": "", "event": "...", "one_time_credential": false}}]}}'
)


def prompt_reminder_extract(input: Any, context: Any) -> str:
    return _PROMPT.format(now=input.get("now") or "", source=input.get("source") or "", text=(input.get("text") or "")[:6000],
                          context=(input.get("context") or "(none)")[-6000:])


def _moment(text: str) -> "tuple[datetime | date, bool]":
    """(the moment, whether it is a bare date); ValueError when it is neither."""
    text = text.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text), True
    return datetime.fromisoformat(text), False


def verify_reminder_extract(input: Any, output: Any) -> Optional[str]:
    items = output.get("reminders")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        return f'"reminders" must be a list of at most {MAX_ITEMS} items'
    now = None
    try:
        now = datetime.fromisoformat(str(input.get("now")))
    except ValueError:
        pass
    for item in items:
        if not isinstance(item, dict) or not str(item.get("note") or "").strip() or not str(item.get("event") or "").strip():
            return 'every item needs "note" and "event"'
        try:
            start, bare = _moment(str(item.get("start_iso") or ""))
        except ValueError:
            return '"start_iso" must be an ISO 8601 time with a UTC offset, or a date YYYY-MM-DD for an all-day event'
        if bare != bool(item.get("all_day")):
            return '"all_day" must be true exactly when "start_iso" is a bare date'
        if not bare and start.tzinfo is None:
            return '"start_iso" must carry a UTC offset'
        if now is not None and now.tzinfo is not None:
            if (bare and start < now.date()) or (not bare and start <= now):
                return '"start_iso" must not be in the past'
        for key in ("end_iso", "remind_at_iso"):
            if str(item.get(key) or "").strip():
                try:
                    other, other_bare = _moment(str(item[key]))
                except ValueError:
                    return f'"{key}" must be an ISO 8601 time with a UTC offset (or empty)'
                if key == "remind_at_iso" and (other_bare or other.tzinfo is None):
                    return '"remind_at_iso" must be a time with a UTC offset (or empty)'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            REMINDER_EXTRACT, "5",
            "Finds significant dated events and deadlines in a message or letter, for the owner's calendar.",
            input_schema=_object({"text": _STRING, "source": _STRING, "now": _STRING, "context": _STRING}, required=["text"]),
            output_schema=_object({"reminders": {"type": "array", "items": {"type": "object"}}}),
            build_prompt=prompt_reminder_extract, verify=verify_reminder_extract,
        ),
    ]
