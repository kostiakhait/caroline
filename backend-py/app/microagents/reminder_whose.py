"""reminder.whose -- whose reminder a note is: the owner's (a matter of his life he is to be reminded of) or Caroline's own
(work she does herself). The two are kept apart by code (owner's order, 2026-12-27: «Нужно разделить расписания.
Жестко»): the owner's go to his calendar (app/user_calendar.py), which reminds him; her schedule (schedule.json) holds
only her own tasks. She had put the owner's reminders into her own schedule against her instructions (2026-12-20,
fifteen grant deadlines "напомнить Косте"), and a firing of one of her own was told to the owner as a reminder.

Client-side only: run through the local microagent ladder by app/plugins/scheduler_plugin.py, for a new or changed
reminder and for the records of her schedule nobody has checked yet."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

REMINDER_WHOSE = "reminder.whose"

WHOSE = ("owner", "caroline")

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An assistant (Caroline) works for her owner. A reminder note below was written for a moment in time. Decide whose "
    "reminder it is.\n\n"
    "\"owner\": its point is that the OWNER is told or reminded of something of HIS when the time comes -- an "
    "appointment, a meeting, a payment or a bill due, a deadline, a renewal, an expiry, a date, a call or a thing HE is "
    "to do, a fact he asked to be reminded of. Words like \"remind me\", \"remind <the owner>\", \"note to <the owner>\", "
    "\"tell <the owner>\", or a note addressed to him (\"pay...\", \"renew...\") point here. A note that only asks to "
    "remind him of a deadline is the owner's even when it adds what to look at.\n"
    "\"caroline\": work SHE does herself with her tools when the time comes -- continue or finish a task of hers, check a "
    "mailbox, a site, a status or an account, prepare or upload something, write a report, follow up on her own work, "
    "routine upkeep. That she tells the owner the result afterwards does not make it his.\n"
    "When a note asks for both, answer by its main point: is the essence that he is reminded (owner), or that she does "
    "a piece of work (caroline)?\n\n"
    "Note:\n{note}\n\nSchedule: {schedule}\n\n"
    "For \"owner\" also give a short title for his calendar, in the note's own language (what it is about, at most ten "
    "words).\n"
    'Reply with a JSON object: {{"whose": "owner" | "caroline", "title": "<calendar title for owner, else empty>", '
    '"why": "<one sentence>"}}'
)


def prompt_reminder_whose(input: Any, context: Any) -> str:
    return _PROMPT.format(note=str(input.get("note") or ""), schedule=str(input.get("schedule") or ""))


def verify_reminder_whose(input: Any, output: Any) -> Optional[str]:
    if output.get("whose") not in WHOSE:
        return f'"whose" must be one of {", ".join(WHOSE)}'
    if output.get("whose") == "owner" and not str(output.get("title") or "").strip():
        return '"title" must be the calendar title for "owner"'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            REMINDER_WHOSE, "1",
            "Decides whether a reminder note is the owner's (he is to be reminded) or Caroline's own work.",
            input_schema=_object({"note": _STRING, "schedule": _STRING}),
            output_schema=_object({"whose": _STRING, "title": _STRING, "why": _STRING}, required=["whose", "why"]),
            build_prompt=prompt_reminder_whose, verify=verify_reminder_whose,
        ),
    ]
