"""memory.formulate -- a standing rule of the owner's, or the note of a reminder, written as a clear instruction in a
general form before it is kept (owner's order 2026-12-27: «Для правил (и для заметок) нужен отдельный микроагент,
формулирующий их в общем виде и в формате инструкции, сейчас это прям странное нагромождение слов»). The rules had been
stored as his words were said ("Пожалуйста, никогда больше не пересказывай мне мой телеграм", "эти 450 старых писем
выбрасывай"), one rule four times in two languages, with tool names inside.

Client-side only: run through the local microagent ladder by app/instruction_capture.py (rules) and
app/plugins/scheduler_plugin.py (notes)."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

FORMULATE = "memory.formulate"
CAREFUL = True   # what it writes is kept for months and read before every action: a changed meaning cannot be taken back

KINDS = ("rule", "note")
STATUSES = ("ok", "same", "unclear")

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_RULE = (
    "An assistant (Caroline) keeps her owner's standing rules and reads all of them before every action. Below is a "
    "rule as it was caught from his words, with the conversation it came from, and the rules already kept.\n\n"
    "Keep its MEANING exactly: change the wording, never what it says. A statement of fact stays a fact the assistant "
    "acts on (\"All passwords are in the Notes\" -> \"Look for passwords in the Notes: all of them are there\", never "
    "\"Keep passwords in the Notes\"); a ban stays exactly as wide as it was (a ban on one mailbox is not a ban on all); "
    "nothing is added that the rule and its conversation do not say.\n"
    "Write it as ONE clear instruction to the assistant: imperative, in a general form that will hold every time "
    "(not \"this letter\", \"these 450\", \"from here\" -- name what it is about), self-contained (understood without the "
    "conversation), short, with every specific it needs (senders, addresses, services, accounts, exceptions) and nothing "
    "else: no politeness, no emotion, no quotes of his speech, no tool or function names, no internal mechanics. Refer "
    "to the owner as \"the owner\". Write it in the language the rule was given in.\n"
    "If one of the kept rules already says the same (in any wording or language), answer \"same\" with its id and the "
    "merged text: one instruction that holds both, nothing lost. If what it means cannot be told without the "
    "conversation and the conversation does not tell it either, answer \"unclear\" and say what is missing.\n\n"
    "Rule as caught:\n{text}\n\nThe conversation it came from (may be empty):\n---\n{context}\n---\n\n"
    "Rules already kept:\n{stored}\n\n"
    'Reply with a JSON object: {{"status": "ok" | "same" | "unclear", "text": "<the instruction; for same, the merged '
    'one>", "same_as": "<id of the kept rule, for same>", "missing": "<what is missing, for unclear>"}}'
)

_NOTE = (
    "An assistant (Caroline) writes notes to herself, to be read when a reminder fires, in a fresh conversation that "
    "knows nothing else. Below is such a note as she wrote it.\n\n"
    "Keep its MEANING exactly: change the wording, never what is to be done or who does it. The owner is the person "
    "she works for (she may call him by name); never turn a thing she is to do into a thing he is to do or back. Nothing "
    "is added that the note does not say.\n"
    "Write it as ONE clear instruction: imperative, self-contained, short, saying exactly what is to be done and about "
    "what (names, ids, addresses, links it needs), and nothing else: no reasoning, no history, no repetitions, no tool "
    "or function names. When the point is that the owner is told or reminded of something, say so (\"Remind the owner "
    "that...\"). Keep every date and time exactly as the note has it and never add one it does not have. Write it in the "
    "language the note was written in. Answer \"unclear\" only when it cannot be told from the note WHAT it is about or "
    "what is to be done; details she will have to look up when it fires (an address, a case number) do not make it "
    "unclear -- keep the note and say what to look up. For unclear, say what is missing.\n\n"
    "Note:\n{text}\n\n"
    'Reply with a JSON object: {{"status": "ok" | "unclear", "text": "<the instruction>", "same_as": "", '
    '"missing": "<what is missing, for unclear>"}}'
)


_TOOLS = (
    "\n\nThe text names some of the assistant's own functions. Here is what each does; write the action itself, in plain "
    "words, instead of the name, and never guess an action from a name:\n{tools}"
)


def _tools(input: Any) -> str:
    tools = input.get("tools") or {}
    return _TOOLS.format(tools="\n".join(f"- {name}: {what}" for name, what in tools.items())) if tools else ""


def prompt_formulate(input: Any, context: Any) -> str:
    if input.get("kind") == "note":
        return _NOTE.format(text=str(input.get("text") or "")) + _tools(input)
    stored = input.get("stored") or []
    return _RULE.format(
        text=str(input.get("text") or ""), context=str(input.get("context") or ""),
        stored="\n".join(f"- [{s.get('id')}] {s.get('text')}" for s in stored) if stored else "(none)",
    ) + _tools(input)


def verify_formulate(input: Any, output: Any) -> Optional[str]:
    status = output.get("status")
    if status not in STATUSES or (input.get("kind") == "note" and status == "same"):
        return f'"status" must be one of {", ".join(STATUSES if input.get("kind") != "note" else ("ok", "unclear"))}'
    if status in ("ok", "same") and not str(output.get("text") or "").strip():
        return '"text" must be the instruction'
    if status == "same" and output.get("same_as") not in {s.get("id") for s in input.get("stored") or []}:
        return '"same_as" must be the id of one of the rules already kept'
    if status == "unclear" and not str(output.get("missing") or "").strip():
        return '"missing" must say what is missing'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            FORMULATE, "1",
            "Writes a standing rule or a reminder note as a clear, general, self-contained instruction.",
            input_schema=_object({"kind": _STRING, "text": _STRING, "context": _STRING,
                                  "stored": {"type": "array", "items": _object({"id": _STRING, "text": _STRING})},
                                  "tools": {"type": "object", "additionalProperties": _STRING}},
                                 required=["kind", "text"]),
            output_schema=_object({"status": _STRING, "text": _STRING, "same_as": _STRING, "missing": _STRING},
                                  required=["status"]),
            build_prompt=prompt_formulate, verify=verify_formulate,
        ),
    ]
