"""mail.importance -- which letters of a list are important to the owner (2026-11-30).

Important: a letter on the owner's own affairs that matters -- a matter waiting for an answer, a decision or an action,
deadlines and appointments, documents, official matters, health, family, money, work in progress -- whoever sent it.
Until 2026-12-02 only a letter a PERSON wrote could be important, so an institution's automatic letter on the owner's
own case (a visa centre asking for documents within three days) was judged a notice and dropped. Mailings,
promotions and routine notices are not important. The owner's own rules about importance, given in the dialogue, are standing rules and are passed in; they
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
    "IMPORTANT: a letter about the owner's own affairs that matters -- whether a person wrote it or an organisation's "
    "system sent it on the owner's own case: something that waits for the owner's answer, decision or action; a "
    "deadline or an appointment; a request for documents or information; a decision on the owner's application, "
    "case, order or account; official matters (government offices, consulates and visa centres, courts, taxes, "
    "insurance claims); health and medical care; schools and children; family and close people; money owed, a "
    "payment that failed or was not expected; contracts; work in progress and the people the owner works with.\n"
    "NOT important: newsletters, mailing lists, digests, promotions and marketing, cold offers, social network "
    "notifications, routine receipts and confirmations that ask for nothing, automatic notices that need no action.\n"
    "When in doubt whether a letter on the owner's own affairs needs them, it is important.\n"
    "The owner's OWN RULES about importance come first; where one applies, follow it over the default above. A rule "
    "not to report some sender or kind of letter makes every such letter NOT important, whatever it says; a rule to "
    "report something makes it important:\n"
    "{rules}\n\n"
    "WHAT THE OWNER ASKED AND WAS TOLD in the last half hour (a letter that only CONFIRMS what the owner has just done or "
    "asked for -- a payment he made, a password or code he requested, a reply he sent -- asks nothing of him and is NOT "
    "important):\n{recent}\n\nLETTERS:\n{letters}\n\n"
    'Reply with JSON: {{"important": []}} with the numbers of the important letters'
)


def prompt_importance(input: Any, context: Any) -> str:
    rules = "\n".join(f"- {r}" for r in input.get("rules") or []) or "(none)"
    letters = "\n".join(
        f"[{i}] from: {m.get('from', '')} | subject: {m.get('subject', '')} | text: {str(m.get('preview', ''))[:300]}"
        for i, m in enumerate(input["messages"], 1))
    recent = "\n".join(f"- {r}" for r in input.get("recent") or []) or "(nothing)"
    return _PROMPT.format(rules=rules, recent=recent, letters=letters)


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
            input_schema=_object({"rules": {"type": "array", "items": _STRING}, "recent": {"type": "array", "items": _STRING},
                                  "messages": {"type": "array", "items": _object({"from": _STRING, "subject": _STRING, "preview": _STRING})}}),
            output_schema=_object({"important": {"type": "array", "items": {"type": "integer"}}}),
            build_prompt=prompt_importance, verify=verify_importance,
        ),
    ]


async def important_numbers(rules: list[str], messages: list[dict[str, str]], recent: list[str] | None = None) -> set[int] | None:
    """Numbers (from 1) of the important letters; None when it could not be judged."""
    from app.logging_setup import log_event
    from app.plugins.voice_api import _run_local_microagent

    given = {"rules": rules, "recent": recent or [], "messages": messages}
    try:
        result = await _run_local_microagent(IMPORTANCE, "app.microagents.mail_importance", given)
    except Exception as exc:  # noqa: BLE001
        log_event("plugin:email", "mail_importance_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return None
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict) or verify_importance(given, output):
        return None
    from app.microagents.mail_muted import is_muted

    # The judge sees many letters and rules at once and misses rules; each letter it calls important is asked alone.
    kept = set()
    for n in output["important"]:
        if not await is_muted(rules, messages[n - 1]):
            kept.add(n)
    return kept
