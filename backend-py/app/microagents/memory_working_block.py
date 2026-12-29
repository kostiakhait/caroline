"""memory.working_block -- the block of working memory for the system prompt, assembled by a microagent (owner's order 2026-12-29:
working memory is not cut and nothing is pushed out of it; a microagent gathers what is needed, up to 2000 characters, into the prompt).

Client-side only: run through the local microagent ladder by app/working_memory.py."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

WORKING_BLOCK = "memory.working_block"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An assistant (Caroline) keeps a working memory of facts it keeps handy: credentials, contacts, commands that worked, "
    "references, events, other facts. All of them are stored; only a block of at most {budget} characters goes into her "
    "system prompt, and you assemble that block. Below is everything stored, with how many times and when each fact was "
    "last used, and the latest request of the owner (may be empty).\n\n"
    "Gather into the block everything she is likely to need now: first what the latest request touches, then what is used "
    "often (use count) and lately (last used). Keep each chosen fact whole and unchanged -- never shorten, merge or reword a "
    "value (a password, a number or an address cut by a character is wrong). Leave out a fact rather than cut it. Write one "
    "line per fact as `[category] key: value`, under the first line "
    "\"Things you've chosen to keep handy (update via remember_fact, remove via forget_fact if stale):\". "
    "The block must be at most {budget} characters in all.\n\n"
    "Latest request:\n{request}\n\nStored facts (JSON):\n{facts}\n\n"
    'Reply with a JSON object: {{"text": "<the block>"}}. When nothing is stored, "text" is an empty string.'
)


def prompt_working_block(input: Any, context: Any) -> str:
    import json

    return _PROMPT.format(budget=input.get("budget"), request=str(input.get("request") or "(none)"),
                          facts=json.dumps(input.get("facts") or [], ensure_ascii=False))


def verify_working_block(input: Any, output: Any) -> Optional[str]:
    text = output.get("text")
    if not isinstance(text, str):
        return '"text" must be a string'
    if len(text) > int(input.get("budget") or 0):
        return f'"text" must be at most {input.get("budget")} characters, yours is {len(text)}: leave facts out, never cut one'
    stored = {str(f.get("value")) for f in input.get("facts") or []}
    for line in text.splitlines()[1:]:
        if line.strip() and not any(v in line for v in stored):
            return f'a line does not carry a stored value unchanged: "{line[:80]}"'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            WORKING_BLOCK, "1",
            "Assembles the working-memory block of the system prompt from everything stored, within a character budget.",
            input_schema=_object({"facts": {"type": "array", "items": _object({
                "category": _STRING, "key": _STRING, "value": _STRING, "uses": {"type": "integer"}, "last_used": _STRING})},
                "budget": {"type": "integer"}, "request": _STRING}, required=["facts", "budget"]),
            output_schema=_object({"text": _STRING}),
            build_prompt=prompt_working_block, verify=verify_working_block,
        ),
    ]
