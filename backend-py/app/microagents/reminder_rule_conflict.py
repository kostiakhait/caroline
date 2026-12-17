"""reminder.rule.conflict -- does the text of a recurring reminder contradict a rule the user gave (2026-11-30)?

A recurring task keeps the words of the day it was made; what the user said later lived only in chat, and every
run followed the old text.

Not an evolvable role: run on the local microagent ladder. Client-side only."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

CONFLICT = "reminder.rule.conflict"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "A user's assistant runs recurring tasks from texts written earlier. The user has since given rules. Find the "
    "places where a task text tells the assistant to do what a rule forbids, or not to do what a rule requires. "
    "Only a real contradiction counts: a text that simply does not mention the rule is fine.\n\n"
    "For each contradiction give: reminder_id; rule: the rule's text; sentence: the contradicting piece of the "
    "task text, copied EXACTLY; replacement: what should stand there instead, in the language of the task text "
    '("" to delete it). No contradiction: an empty list.\n\n'
    "RULES:\n{rules}\n\nTASKS:\n{reminders}\n\n"
    'Reply with JSON: {{"conflicts": [{{"reminder_id": "...", "rule": "...", "sentence": "...", "replacement": ""}}]}}'
)


def prompt_conflict(input: Any, context: Any) -> str:
    return _PROMPT.format(
        rules="\n".join(f"- {r}" for r in input["rules"]),
        reminders="\n\n".join(f"### id {r['id']}\n{r['note']}" for r in input["reminders"]),
    )


def verify_conflict(input: Any, output: Any) -> Optional[str]:
    conflicts = output.get("conflicts")
    if not isinstance(conflicts, list):
        return '"conflicts" must be a list'
    notes = {r["id"]: r["note"] for r in (input or {}).get("reminders") or []}
    for conflict in conflicts:
        note = notes.get(conflict.get("reminder_id"))
        if note is None:
            return '"reminder_id" must be one of the task ids'
        if not str(conflict.get("sentence") or "").strip() or conflict["sentence"] not in note:
            return '"sentence" must be copied exactly from that task text'
    return None


def llm_agents() -> List["M.Agent"]:
    conflict = _object({"reminder_id": _STRING, "rule": _STRING, "sentence": _STRING, "replacement": _STRING})
    return [
        M.Agent(
            CONFLICT, "1",
            "Finds where the text of a recurring task contradicts a rule the user gave.",
            input_schema=_object({
                "rules": {"type": "array", "items": _STRING},
                "reminders": {"type": "array", "items": _object({"id": _STRING, "note": _STRING})},
            }),
            output_schema=_object({"conflicts": {"type": "array", "items": conflict}}),
            build_prompt=prompt_conflict, verify=verify_conflict,
        ),
    ]
