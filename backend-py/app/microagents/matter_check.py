"""matter.check -- before a matter is kept (a reminder of hers, an event of the owner's calendar), whether she has grounds
to think it matters to the owner, what kind of date it carries, and whether that date is his own word (owner's order
2026-12-27: «Кэролайн вообще не должна заботиться вопросами, которые не важны для пользователя... Если у нее нет
оснований считать вопрос важным, она должна однократно спросить»; «Все даты, которые не подтвердил пользователь» are
tentative and confirmed with him).

Client-side only: run through the local microagent ladder by app/matters.py. What follows from the answer is code."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

MATTER_CHECK = "matter.check"
CAREFUL = True   # a wrong "no grounds" asks him about his own matter, a wrong "he named it" drops a date's confirmation

DATE_KINDS = ("matter", "wakeup")

_STRING = {"type": "string"}
_BOOL = {"type": "boolean"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An assistant (Caroline) works for her owner. She is about to keep the matter below (a reminder of hers or an event "
    "in the owner's calendar), with the time it carries. Judge it against the owner's own words.\n\n"
    "1. grounds: does she have grounds to think this matters to the OWNER? Yes when the owner himself asked for it, "
    "ordered something about it, called it important or is visibly dealing with it in the dialogue below; when it "
    "continues work he gave her; or when missing it costs him something real: money lost or a penalty, a legal or court "
    "matter, his health, his children, an account, a service or data of his that would be lost or cut off, an obligation "
    "of his with a deadline. No when it is something she or a letter brought up and nothing above holds: newsletters, "
    "offers, notices, \"you may want to\", things of other people, work she thought up herself.\n"
    "2. date_kind: \"matter\" when the time is a date of the matter itself in the world (a deadline, a due date, an "
    "appointment, an expiry, an event); \"wakeup\" when it is only when she comes back to her own work (check again, "
    "continue, look in an hour).\n"
    "3. date_by_owner: true only when a message of the OWNER (lines marked as his) in the dialogue below names this very "
    "date or time; quote it to yourself. A date in her note, in a letter, in her own messages, or a guess from \"in "
    "April\" is not his. With no message of his naming it: false.\n"
    "4. dismissed: true when it is the same matter as one the owner has dismissed (list below) -- the same thing, "
    "whatever the wording or language.\n\n"
    "Matter:\n{note}\n\nIts time: {when}\nWhere it came from: {source}\n\n"
    "The owner's recent dialogue with her (may be empty):\n---\n{dialogue}\n---\n\n"
    "Matters the owner dismissed:\n{dismissed}\n\n"
    'Reply with a JSON object: {{"grounds": true | false, "date_kind": "matter" | "wakeup", "date_by_owner": true | '
    'false, "dismissed": true | false, "why": "<one sentence>"}}'
)


def prompt_matter_check(input: Any, context: Any) -> str:
    dismissed = input.get("dismissed") or []
    return _PROMPT.format(
        note=str(input.get("note") or ""), when=str(input.get("when") or "none"), source=str(input.get("source") or ""),
        dialogue=str(input.get("dialogue") or ""),
        dismissed="\n".join(f"- {d}" for d in dismissed) if dismissed else "(none)",
    )


def verify_matter_check(input: Any, output: Any) -> Optional[str]:
    for key in ("grounds", "date_by_owner", "dismissed"):
        if not isinstance(output.get(key), bool):
            return f'"{key}" must be true or false'
    if output.get("date_kind") not in DATE_KINDS:
        return f'"date_kind" must be one of {", ".join(DATE_KINDS)}'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            MATTER_CHECK, "1",
            "Whether a matter has grounds to matter to the owner, what kind of date it carries and whether he named it.",
            input_schema=_object({"note": _STRING, "when": _STRING, "source": _STRING, "dialogue": _STRING,
                                  "dismissed": {"type": "array", "items": _STRING}}, required=["note"]),
            output_schema=_object({"grounds": _BOOL, "date_kind": _STRING, "date_by_owner": _BOOL, "dismissed": _BOOL,
                                   "why": _STRING}),
            build_prompt=prompt_matter_check, verify=verify_matter_check,
        ),
    ]
