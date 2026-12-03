"""turn.instruction.detect -- does a message of the user state a lasting rule (2026-11-30)?

Standing rules used to depend on the model remembering to call instruction_add; it never did, so a rule given
again and again was lost every time. Now every real user message is looked at here, and the code stores what is
found (app/instruction_capture.py).

Not an evolvable role: run on the local microagent ladder. Client-side only."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

DETECT = "turn.instruction.detect"
APPLIES = ("future", "this_task", "withdrawn")

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_RULE = _object({
    "text": _STRING,
    "same_as": _STRING,
    "strength": {"type": "string", "enum": ["normal", "stressed", "broken"]},
    "notify": {"type": ["object", "null"]},
    "applies": {"type": "string", "enum": list(APPLIES)},
}, required=["text", "same_as", "strength", "notify", "applies"])

_PROMPT = (
    "A user wrote to their assistant. Find every LASTING RULE in the user's messages: something about how the "
    "assistant must behave from now on, beyond the task in hand -- \"never ...\", \"always ...\", \"from now on ...\", "
    "\"stop doing ...\", \"I asked you not to ...\", a correction of the assistant's habits that will apply again. "
    "In any language.\n\n"
    "NOT rules: a request for the current task (\"send it to him\", \"don't send this one yet\"); a question; a fact "
    "about the world; anger without any rule in it; text the user quotes or pasted from somebody else.\n\n"
    "An instruction about the thing being done NOW is not a rule, however firmly or imperatively it is put: a "
    "correction of the draft, letter, file or action in hand (who it goes from, who gets a copy, what to put in or "
    "leave out), an answer to the assistant's question, an order about these recipients or this piece of work. It is "
    "a rule only when the words themselves, or their plain meaning, reach beyond this task to later, different ones. "
    "When in doubt it is not a rule: a rule wrongly stored does harm for months.\n\n"
    "Withdrawals: when the user says that a STORED rule is not permanent, was meant for one case only, or cancels "
    "it, list it with applies \"withdrawn\" and its id in same_as.\n\n"
    "For each rule give:\n"
    "- applies: \"future\" (holds from now on), \"this_task\" (only the task in hand: it will not be stored) or "
    "\"withdrawn\";\n"
    "- text: the rule in the user's own words and language, short, complete enough to be understood alone months "
    "later (name what \"it\" or \"that\" refers to, using the context);\n"
    "- same_as: the id of the stored rule that already says this (judge by meaning), else \"\";\n"
    "- strength: \"broken\" when the user says it was asked before or is angry that it was not followed; "
    "\"stressed\" when they insist; else \"normal\".\n"
    "- notify (always give it): null, unless the rule is about being TOLD of incoming messages -- which messages to "
    "report, retell, comment on, "
    "collect or keep quiet about). Then {{\"mode\": \"silent\" (do not tell the user at all) | \"digest\" (only "
    "collected, now and then) | \"important\" (tell only what is important by the user's own words, collect the rest) | \"report\" (tell as they come), \"service\": the messenger's name in lower case or \"\" "
    "for all, \"account\": \"owner\" (the user's own accounts) | \"self\" (the assistant's) | \"\" , \"chat\": the "
    "name of the one chat or sender it is about, as the messenger shows it, or \"\"}}.\n"
    "One rule stated several times is ONE entry. No rule: an empty list.\n\n"
    "STORED RULES:\n{stored}\n\nWHAT THE ASSISTANT SAID BEFORE (context only):\n<<<\n{context}\n>>>\n\n"
    "THE USER'S MESSAGES:\n<<<\n{message}\n>>>\n\n"
    'Reply with JSON: {{"rules": [{{"text": "...", "same_as": "", "strength": "normal", "notify": null, "applies": "future"}}]}}'
)


def prompt_detect(input: Any, context: Any) -> str:
    stored = "\n".join(f"- id {r['id']}: {r['text']}" for r in input.get("stored") or []) or "(none)"
    return _PROMPT.format(stored=stored, context=input.get("context") or "", message=input["message"])


def verify_detect(input: Any, output: Any) -> Optional[str]:
    rules = output.get("rules")
    if not isinstance(rules, list):
        return '"rules" must be a list'
    known = {r["id"] for r in (input or {}).get("stored") or []}
    for rule in rules:
        if not isinstance(rule, dict) or not str(rule.get("text") or "").strip():
            return "every rule needs a text"
        if rule.get("same_as") and rule["same_as"] not in known:
            return '"same_as" must be a stored id or ""'
        if rule.get("applies") not in APPLIES:
            return 'every rule needs "applies": future, this_task or withdrawn'
        if rule["applies"] == "withdrawn" and not rule.get("same_as"):
            return 'a withdrawn rule needs its stored id in "same_as"'
        if "notify" not in rule:
            return 'every rule needs "notify" (null when it is not about being told of incoming messages)'
        notify = rule["notify"]
        if notify is not None and (not isinstance(notify, dict) or notify.get("mode") not in ("silent", "digest", "important", "report")):
            return '"notify" must be null or an object whose "mode" is silent, digest, important or report'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            DETECT, "1",
            "Finds the lasting rules a user states about the assistant's behaviour.",
            input_schema=_object({
                "message": _STRING, "context": _STRING,
                "stored": {"type": "array", "items": _object({"id": _STRING, "text": _STRING})},
            }),
            output_schema=_object({"rules": {"type": "array", "items": _RULE}}),
            build_prompt=prompt_detect, verify=verify_detect,
        ),
    ]
