"""mail.importance -- which letters of a list are important to the owner (2026-11-30).

Important: a letter from a person (not a mailing, a notification or an automatic message) on a subject that matters to
the owner: a matter waiting for an answer or a decision, money, documents, deadlines, people close to them, work in
progress. The owner's own rules about importance, given in the dialogue, are standing rules and are passed in; they
override this default. Not an evolvable role: run on the local microagent ladder. Client-side only."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

IMPORTANCE = "mail.importance"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "Letters arrived in a person's mailbox, numbered. Decide which are IMPORTANT to the owner of the mailbox.\n"
    "IMPORTANT: written by a person (not a mailing list, a newsletter, a notification, a receipt, an automatic or "
    "marketing message) AND about something that matters: a matter that waits for the owner's answer or decision, money, "
    "contracts and documents, deadlines, work in progress, family and close people.\n"
    "NOT important: newsletters, promotions, service notices, automatic reports, social network notifications, "
    "anything sent by a system.\n"
    "The owner's OWN RULES about importance come first; where one applies, follow it over the default above:\n"
    "{rules}\n\nLETTERS:\n{letters}\n\n"
    'Reply with JSON: {{"important": []}} with the numbers of the important letters'
)


def prompt_importance(input: Any, context: Any) -> str:
    rules = "\n".join(f"- {r}" for r in input.get("rules") or []) or "(none)"
    letters = "\n".join(
        f"[{i}] from: {m.get('from', '')} | subject: {m.get('subject', '')} | text: {str(m.get('preview', ''))[:300]}"
        for i, m in enumerate(input["messages"], 1))
    return _PROMPT.format(rules=rules, letters=letters)


def verify_importance(input: Any, output: Any) -> Optional[str]:
    numbers = output.get("important")
    count = len((input or {}).get("messages") or [])
    if not isinstance(numbers, list) or any(type(n) is not int or not 1 <= n <= count for n in numbers):
        return '"important" must be a list of letter numbers'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            IMPORTANCE, "1", "Decides which letters are important to the mailbox's owner.",
            input_schema=_object({"rules": {"type": "array", "items": _STRING},
                                  "messages": {"type": "array", "items": _object({"from": _STRING, "subject": _STRING, "preview": _STRING})}}),
            output_schema=_object({"important": {"type": "array", "items": {"type": "integer"}}}),
            build_prompt=prompt_importance, verify=verify_importance,
        ),
    ]


async def important_numbers(rules: list[str], messages: list[dict[str, str]]) -> set[int] | None:
    """Numbers (from 1) of the important letters; None when it could not be judged."""
    from app.logging_setup import log_event
    from app.plugins.voice_api import _run_local_microagent

    given = {"rules": rules, "messages": messages}
    try:
        result = await _run_local_microagent(IMPORTANCE, "app.microagents.mail_importance", given)
    except Exception as exc:  # noqa: BLE001
        log_event("plugin:email", "mail_importance_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return None
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict) or verify_importance(given, output):
        return None
    return set(output["important"])
