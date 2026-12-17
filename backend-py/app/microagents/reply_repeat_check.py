"""reply.repeat.check -- does a message to the user only say again what he was just told (2026-11-30)?

Text similarity misses a repeat in other words: a rule acknowledged ("Understood, I will not") was acknowledged
again 27 s later ("Remembered: I do not"), after the user had already asked for something else.

Used for a message of an internal turn that closely follows a reply, and for the pending-question reminder
(app/open_questions.py). Not an evolvable role: run on the local microagent ladder. Client-side only."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

REPEAT = "reply.repeat.check"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An assistant is about to show its user a NEW message. EARLIER is what the user was just shown. Decide: does NEW "
    "only say again what EARLIER already said -- the same acknowledgement, answer, promise or question, in whatever "
    "words or language -- with nothing the user does not already know? A new fact, result, document, question or "
    "change of state means it is NOT a repeat. A draft or a written text (a letter, a message to someone, a document) "
    "is NOT a repeat even when it is made of points EARLIER only acknowledged or listed -- unless EARLIER already "
    "showed that same draft.\n\n"
    "EARLIER:\n<<<\n{earlier}\n>>>\n\nNEW:\n<<<\n{new}\n>>>\n\n"
    'Reply with JSON: {{"repeat": true}} or {{"repeat": false}}'
)


def prompt_repeat(input: Any, context: Any) -> str:
    return _PROMPT.format(earlier=input["earlier"], new=input["new"])


def verify_repeat(input: Any, output: Any) -> Optional[str]:
    return None if isinstance(output.get("repeat"), bool) else '"repeat" must be true or false'


QUESTIONS = "reply.question.check"

_QUESTIONS_PROMPT = (
    "An assistant is about to show its user a NEW message, given as numbered paragraphs. EARLIER is the recent "
    "dialogue. Which paragraphs do NOTHING but remind the user of a question, a request for approval or a decision "
    "that EARLIER already put to the user and the user has not settled -- in whatever words or language?\n\n"
    "NOT such a paragraph: one that asks something for the first time; one that adds a new fact, result or draft "
    "about that question; one about what the user's CURRENT message asks for or works on; one that asks about a "
    "draft, text or result shown in the other paragraphs of NEW itself, unless EARLIER already showed that same "
    "draft and asked about it -- the paragraphs are one message, a question under a new draft is a new question.\n\n"
    "EARLIER:\n<<<\n{earlier}\n>>>\n\nCURRENT MESSAGE OF THE USER (empty: none):\n<<<\n{asked}\n>>>\n\n"
    "NEW:\n{paragraphs}\n\n"
    'Reply with JSON: {{"reminders": []}} with the numbers of such paragraphs'
)


def prompt_questions(input: Any, context: Any) -> str:
    paragraphs = "\n".join(f"[{i}] {p}" for i, p in enumerate(input["paragraphs"], 1))
    return _QUESTIONS_PROMPT.format(earlier=input["earlier"], asked=input.get("asked") or "", paragraphs=paragraphs)


def verify_questions(input: Any, output: Any) -> Optional[str]:
    numbers = output.get("reminders")
    count = len((input or {}).get("paragraphs") or [])
    if not isinstance(numbers, list) or any(type(n) is not int or not 1 <= n <= count for n in numbers):
        return '"reminders" must be a list of paragraph numbers'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            REPEAT, "1", "Decides whether a message only repeats what the user was just shown.",
            input_schema=_object({"earlier": _STRING, "new": _STRING}),
            output_schema=_object({"repeat": {"type": "boolean"}}),
            build_prompt=prompt_repeat, verify=verify_repeat,
        ),
        M.Agent(
            QUESTIONS, "1", "Finds the paragraphs that only remind the user of a question already asked.",
            input_schema=_object({"earlier": _STRING, "asked": _STRING, "paragraphs": {"type": "array", "items": _STRING}}),
            output_schema=_object({"reminders": {"type": "array", "items": {"type": "integer"}}}),
            build_prompt=prompt_questions, verify=verify_questions,
        ),
    ]


async def reminder_paragraphs(earlier: str, asked: str, paragraphs: list[str]) -> list[int]:
    """Numbers (from 1) of the paragraphs that only remind of an open question; none when it cannot be judged."""
    from app.logging_setup import log_event
    from app.plugins.voice_api import _run_local_microagent

    given = {"earlier": earlier[-6000:], "asked": asked[:2000], "paragraphs": [p[:1500] for p in paragraphs]}
    try:
        result = await _run_local_microagent(QUESTIONS, "app.microagents.reply_repeat_check", given)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "reply_question_check_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return []
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict) or verify_questions(given, output):
        return []
    return sorted(set(output["reminders"]))


async def says_nothing_new(earlier: str, new: str) -> bool:
    """False when it cannot be judged: a message is not lost on a doubt."""
    from app.logging_setup import log_event
    from app.plugins.voice_api import _run_local_microagent

    if not earlier.strip() or not new.strip():
        return False
    try:
        result = await _run_local_microagent(REPEAT, "app.microagents.reply_repeat_check", {"earlier": earlier[-4000:], "new": new[:4000]})
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "reply_repeat_check_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return False
    output = (result or {}).get("output")
    return (result or {}).get("status") == "ok" and isinstance(output, dict) and output.get("repeat") is True
