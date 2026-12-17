"""turn.instruction.lasting -- the second opinion before a standing rule is written (2026-12-02): the detector took a
correction of one letter ("no, send it from your name with a copy to me") for a rule for good. A candidate is stored
only when this agent, asked that one thing, says the user meant it to hold later too.

Client-side only, on the careful ladder."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

LASTING = "turn.instruction.lasting"
CAREFUL = True

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "A user of an assistant wrote the message below. Someone proposes to save a sentence of it as a permanent rule "
    "the assistant will obey for months, in unrelated tasks. Should it be?\n\n"
    "\"one_task\": it is about the thing in hand -- it corrects or completes the current draft, letter, post, file or "
    "action (sender, recipients, copies, wording, what to include), answers the assistant's question, or gives an "
    "order about this piece of work. Imperative or sharp wording does not change that.\n"
    "\"lasting\": the words say or plainly mean that it holds from now on (always, never, from now on, no longer, "
    "stop doing this, I told you before, remember this, for the future), tell the assistant to quit a habit of its own (giving advice, offering things, "
    "doubting, retelling something), or state a standing fact about how the user wants to be served.\n"
    "When in doubt: one_task.\n\n"
    "WHAT THE ASSISTANT SAID BEFORE (context):\n<<<\n{context}\n>>>\n\nTHE USER'S MESSAGE:\n<<<\n{message}\n>>>\n\n"
    "PROPOSED RULE:\n<<<\n{rule}\n>>>\n\n"
    'Reply with JSON: {{"verdict": "one_task|lasting"}}'
)


def prompt_lasting(input: Any, context: Any) -> str:
    return _PROMPT.format(context=input.get("context") or "", message=input["message"], rule=input["rule"])


def verify_lasting(input: Any, output: Any) -> Optional[str]:
    return None if output.get("verdict") in ("one_task", "lasting") else '"verdict" must be one_task or lasting'


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            LASTING, "1", "Whether a proposed standing rule was meant to hold beyond the task in hand.",
            input_schema=_object({"message": _STRING, "context": _STRING, "rule": _STRING}),
            output_schema=_object({"verdict": _STRING}),
            build_prompt=prompt_lasting, verify=verify_lasting,
        ),
    ]
