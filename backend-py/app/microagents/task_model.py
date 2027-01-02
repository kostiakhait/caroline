"""task.model -- how strong a model one task needs, decided once when the task is taken and held to its end (the owner,
2027-01-01: «Нам нужно сделать выбор модели не на ход, а на задачу. По-прежнему микроагентный»). The level, not the name of
a model: app/task_model.py turns it into a model of the mode the task runs in (Claude, OpenAI or SW).

Client-side only: run through the local microagent ladder."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

TASK_MODEL = "task.model"
LEVELS = ("light", "strong", "strongest")
# One call per task, and its mistake costs the whole task: the careful runtime.
CAREFUL = True

_STRING = {"type": "string"}

_PROMPT = (
    "An AI secretary hands one task to one worker. The worker does the whole task on ONE model, chosen now and not changed "
    "later. Choose the level the task needs:\n\n"
    "- light: routine, narrow, short work with an obvious way to do it and an obvious check: look something up, read a page "
    "or a status and report, set a reminder, sort by a given rule, move or rename files, a short message by a pattern.\n"
    "- strong: ordinary work with judgement: correspondence, a document, comparing offers, publishing by a known procedure, "
    "filling forms, research of an ordinary depth, several steps with tools.\n"
    "- strongest: hard work, where a weak step costs much or the result is judged on quality: 3D modelling of any kind, "
    "code, design, pictures and films, engineering, deep research, negotiation, law, medicine, large money, anything built in "
    "many steps and checked against an original, and work that has already failed once.\n\n"
    "Judge the work itself, not how politely or shortly it was asked for. When in doubt between two levels, take the "
    "stronger one.\n\n"
    "THE TASK:\n{task}\n\n"
    'Reply with a JSON object: {{"level": "light" | "strong" | "strongest", "why": "<one short sentence>"}}'
)


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


def prompt_task_model(input: Any, context: Any) -> str:
    return _PROMPT.format(task=str(input.get("task") or "")[:12000])


def verify_task_model(input: Any, output: Any) -> Optional[str]:
    if output.get("level") not in LEVELS:
        return '"level" must be light, strong or strongest'
    if not str(output.get("why") or "").strip():
        return '"why" must say in one sentence why'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            TASK_MODEL, "1", "Chooses how strong a model one task needs, once for the whole task.",
            input_schema=_object({"task": _STRING}), output_schema=_object({"level": _STRING, "why": _STRING}),
            build_prompt=prompt_task_model, verify=verify_task_model,
        ),
    ]
