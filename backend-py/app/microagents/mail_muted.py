"""mail.muted -- does a stored rule of the owner say that THIS letter is not to be reported (2026-12-05)?

The importance judge looks at many letters and many rules at once, and a small model let a letter from Anthropic through
against a priority-5 "never report" rule. Every letter it calls important is now put, alone, to this agent with the
numbered rules, asked that one thing. Client-side only, on the careful ladder."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

MUTED = "mail.muted"
CAREFUL = True

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "A letter arrived for its owner. The owner has given the assistant standing rules. Does any rule say that this "
    "letter, or letters of its kind or from its sender, must NOT be reported to the owner (never tell, do not report, "
    "forget, treat as spam or unimportant, only on request)? Judge by meaning: a sender may be named in another "
    "language, spelling or form (a company and its mail domain, a transliteration), and a rule may name the kind of "
    "letter (login links, codes, newsletters) rather than the sender. A rule that only concerns other senders or "
    "other kinds of letter does not apply. A rule that asks to report something does not mute it.\n\n"
    "RULES:\n{rules}\n\nLETTER:\nfrom: {sender}\nsubject: {subject}\ntext: {text}\n\n"
    'Reply with JSON: {{"rule": N}} with the number of the rule that mutes the letter, or {{"rule": 0}} when none does'
)


def prompt_muted(input: Any, context: Any) -> str:
    rules = "\n".join(f"{i}. {r}" for i, r in enumerate(input["rules"], 1))
    return _PROMPT.format(rules=rules, sender=input.get("from", ""), subject=input.get("subject", ""),
                          text=str(input.get("preview", ""))[:600])


def verify_muted(input: Any, output: Any) -> Optional[str]:
    n = output.get("rule")
    return None if type(n) is int and 0 <= n <= len(input["rules"]) else '"rule" must be 0 or the number of a rule'


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            MUTED, "1", "Whether a standing rule of the owner says a letter is not to be reported.",
            input_schema=_object({"rules": {"type": "array", "items": _STRING}, "from": _STRING, "subject": _STRING, "preview": _STRING}),
            output_schema=_object({"rule": {"type": "integer"}}),
            build_prompt=prompt_muted, verify=verify_muted,
        ),
    ]


async def is_muted(rules: list[str], message: dict[str, str]) -> bool:
    """True when a rule mutes the message. When it cannot be judged: False (the importance verdict stands)."""
    from app.logging_setup import log_event
    from app.plugins.voice_api import _run_local_microagent

    if not rules:
        return False
    given = {"rules": rules, **message}
    try:
        result = await _run_local_microagent(MUTED, "app.microagents.mail_muted", given)
    except Exception as exc:  # noqa: BLE001
        log_event("plugin:email", "mail_muted_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return False
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict) or verify_muted(given, output):
        return False
    if output["rule"]:
        log_event("plugin:email", "mail_muted_by_rule", rule=output["rule"], sender=str(message.get("from", ""))[:80])
    return bool(output["rule"])
