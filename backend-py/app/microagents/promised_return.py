"""turn.promise.return -- does what Caroline just showed the owner promise that she will come back to the work by herself
later ("I'll try again in a few minutes", "I'll check around 02:00", "as soon as the build ends I'll report")? And is one
of her pending reminders already there to keep that promise?

Owner's order 2026-12-25: a promise to come back must be kept for certain. Writing schedule_reminder was left to the
model, and the words and the schedule parted ways (live: "in a couple of minutes I'll try again" with the only reminder
thirteen minutes later). The backend keeps the promise itself (chat_session_mixins/promised_return.py): this agent
only reads the words.

Client-side only, run through app/microagent_client.py's local Runtime like delivery_completeness.py."""

from __future__ import annotations

from datetime import datetime
from typing import Any, List, Optional

from app.microagent_client import Microagent as M

PROMISED_RETURN = "turn.promise.return"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "You read what an AI assistant has just shown its user at the end of its turn. Decide one thing: does it PROMISE "
    "that the assistant ITSELF will come back to the work LATER, on its own, without the user writing again -- try again, "
    "check again, continue, report a result, look at something once it is ready?\n\n"
    "A promise: \"I'll try again in a few minutes\", \"I'll check again around 02:00\", \"as soon as the build finishes "
    "I'll tell you\", \"I'll report back when it is done\", \"I'll look at it tomorrow morning\".\n"
    "NOT a promise: an offer or a question (\"shall I try again?\", \"I can check later if you want\"); waiting for the "
    "user (\"once you close the tabs, I'll continue\", \"tell me and I'll do it\") -- the user's next message brings that "
    "back by itself; something done right now in this same message; a reminder of the user's own that the assistant only "
    "mentions.\n\n"
    "If there is a promise, give:\n"
    "- pointer: the phrase of the MESSAGE that makes the promise, copied word for word;\n"
    "- due_at_iso: the moment the message's words name for coming back, as an ISO 8601 date-time with the same UTC "
    "offset as NOW. Read the words the way the user would: \"in a couple of minutes\" from NOW, \"around 02:00\" at "
    "02:00, \"when the build ends\" -- when the message itself expects that to be, otherwise the soonest moment the "
    "words allow. Never later than the words say;\n"
    "- note: what has to be done then, in one or two sentences, in the language of the message, with every name, path "
    "and figure the work needs (it is all the assistant will have in front of it when the time comes);\n"
    "- covered_by: the id of a PENDING REMINDER below that is about this same work, or \"\" when none is. Whether its "
    "time fits is not your question: the time is compared by the caller.\n"
    "Without a promise: promises=false and the other fields empty.\n\n"
    "NOW: {now}\n\n"
    "PENDING REMINDERS of this conversation (id | when | note):\n{reminders}\n\n"
    "RECENT DIALOGUE (oldest first) -- for context only:\n{recent_dialogue}\n\n"
    "WHAT THE ASSISTANT HAS JUST SHOWN THE USER:\n---\n{final_text}\n---\n\n"
    "Reply now."
)


def prompt_promised_return(input: Any, context: Any) -> str:
    reminders = "\n".join(f"{r['id']} | {r['schedule']} | {r['note']}" for r in input.get("reminders") or []) or "(none)"
    return _PROMPT.format(now=input["now_iso"], reminders=reminders,
                          recent_dialogue=input.get("recent_dialogue") or "(empty)", final_text=input["final_text"])


def verify_promised_return(input: Any, output: Any) -> Optional[str]:
    if not isinstance(output.get("promises"), bool):
        return '"promises" must be a boolean'
    if not output["promises"]:
        return None
    # The promise must rest on the message's own words, as in delivery_completeness.
    pointer = " ".join(str(output.get("pointer") or "").split())
    text = " ".join(str(input.get("final_text") or "").split())
    if len(pointer) < 4 or pointer.lower() not in text.lower():
        return '"pointer" must be a phrase copied word for word from the message when promises is true'
    try:
        due = datetime.fromisoformat(str(output.get("due_at_iso") or ""))
    except ValueError:
        return '"due_at_iso" must be an ISO 8601 date-time when promises is true'
    if due.tzinfo is None:
        return '"due_at_iso" must carry the UTC offset of NOW'
    if not str(output.get("note") or "").strip():
        return '"note" must say what is to be done when promises is true'
    covered = str(output.get("covered_by") or "")
    if covered and covered not in {str(r.get("id")) for r in input.get("reminders") or []}:
        return '"covered_by" must be the id of one of the pending reminders, or ""'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            PROMISED_RETURN, "1",
            "Reads what the assistant has just shown: does it promise to come back to the work by itself later, when, "
            "what then, and which pending reminder (if any) is about that work.",
            input_schema=_object({"now_iso": _STRING, "reminders": {"type": "array"}, "recent_dialogue": _STRING, "final_text": _STRING},
                                 required=["now_iso", "final_text"]),
            output_schema=_object({"promises": {"type": "boolean"}, "pointer": _STRING, "due_at_iso": _STRING, "note": _STRING, "covered_by": _STRING}),
            build_prompt=prompt_promised_return, verify=verify_promised_return,
        ),
    ]
