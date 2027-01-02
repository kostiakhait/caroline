"""akinakes.agent.models -- the lowest and the highest model of an Akinakes agent's turns, chosen from what its work is
(PLAN-AKINAKES-AGENTS 1ж; the owner, 2026-12-30 and 2026-12-31: the product sets an agent's models by the theme of its
work, nobody sets them by hand on one install). app/akinakes_agents.py runs it when an agent has no models chosen for its
current purpose, description, conditions and instructions (a new agent Caroline gave none, an agent made before the
models existed, an agent whose work was changed).

Client-side only: run through the local microagent ladder."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

AGENT_MODELS = "akinakes.agent.models"
MODELS = ("haiku", "sonnet", "opus")
# A rare call whose mistake costs a whole line of work: the careful runtime.
CAREFUL = True

_STRING = {"type": "string"}

_PROMPT = (
    "An AI assistant runs a background agent for a line of work. Each turn of the agent runs on one of three models, "
    "weakest and cheapest first: haiku < sonnet < opus. Choose the lowest model (min_model) the agent's turns may run on, "
    "and the highest (max_model), from what the work is.\n\n"
    "- Routine, narrow work: watching a page, a status or a mailbox and reporting, sorting by given rules, reminders, "
    "short replies by a pattern. min_model \"\" (no floor), max_model haiku or sonnet.\n"
    "- Ordinary work with judgement: correspondence on a theme, publishing by a known procedure, keeping a channel, "
    "coordinating other agents by a given order. min_model sonnet or \"\", max_model sonnet or opus.\n"
    "- Hard work, where a weak step costs much or the result is judged on quality: making 3D models, code, design, "
    "pictures or films, engineering, research, negotiation, anything built in many steps with tools and checked "
    "against an original. min_model opus, max_model opus.\n\n"
    "When in doubt between two classes, take the harder one.\n\n"
    "THE AGENT'S WORK:\n{work}\n\n"
    'Reply with a JSON object: {{"min_model": "" | "haiku" | "sonnet" | "opus", "max_model": "" | "haiku" | "sonnet" | "opus", '
    '"why": "<one short sentence>"}}'
)


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


def prompt_agent_models(input: Any, context: Any) -> str:
    return _PROMPT.format(work=str(input.get("work") or "")[:12000])


def verify_agent_models(input: Any, output: Any) -> Optional[str]:
    low, high = output.get("min_model"), output.get("max_model")
    for name, value in (("min_model", low), ("max_model", high)):
        if value not in ("", *MODELS):
            return f'"{name}" must be "", haiku, sonnet or opus'
    if low and high and MODELS.index(low) > MODELS.index(high):
        return "min_model may not stand above max_model"
    if not str(output.get("why") or "").strip():
        return '"why" must say in one sentence why'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            AGENT_MODELS, "1",
            "Chooses the lowest and the highest model of an Akinakes agent's turns from what its work is.",
            input_schema=_object({"work": _STRING}),
            output_schema=_object({"min_model": _STRING, "max_model": _STRING, "why": _STRING}),
            build_prompt=prompt_agent_models, verify=verify_agent_models,
        ),
    ]
