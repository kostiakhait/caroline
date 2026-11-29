"""codex.rungs.assign -- which of Codex's models stand on the three rungs of a Codex tab's model ladder (cheap, main,
strongest), judged from the descriptions in Codex's own model list (2026-11-28, explicit instruction: the Codex tab
climbs a ladder of models like the Claude one; OpenAI re-releases its models under new names again and again, so
no model or family name is written in the code -- the rungs are chosen from what the list says about each model).
See app/codex_rungs.py, which runs it only when the list has changed.

Client-side only: run through the local microagent ladder."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

RUNG_ASSIGN = "codex.rungs.assign"
ROLES = ("cheap", "main", "strong")

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An AI assistant answers each request with a ladder of three models, cheapest first: a turn starts on the cheap "
    "model, and only when a checker finds the work unfinished does it go on with the main model, and then with the "
    "strongest. Choose the three models from the provider's current list, by what each model's description says.\n\n"
    "- cheap: the fastest and most affordable model that still does general work (conversation, lookups, simple "
    "errands, routine tool use).\n"
    "- main: the go-to model for coding and everyday work.\n"
    "- strong: the most capable model, for complex and high-stakes work.\n\n"
    "Rules:\n"
    "1. Capability first, as the descriptions state it: \"strong\" is the model described as the most capable of "
    "the list (\"most capable\", \"complex\", \"professional\"), even when it is called previous generation or "
    "legacy; \"cheap\" is the one described as fast, affordable or for easier tasks; \"main\" is the everyday one "
    "between them. Never put a model described as weaker on a higher rung than a model described as stronger.\n"
    "2. Only between models fit for the same rung, take the newer one: one not described as \"previous "
    "generation\", \"legacy\", \"older\" or \"deprecated\", or the higher version number.\n"
    "3. Do not take a model made for one special job (reviewing, approvals, images, computer use, ...) unless "
    "nothing else fits.\n"
    "4. The three models must be different; use the ids exactly as listed.\n\n"
    "THE MODELS (id -- description):\n{models}\n\n"
    "THE RUNGS USED SO FAR: {previous}\n\n"
    'Reply with a JSON object: {{"cheap": "<id>", "main": "<id>", "strong": "<id>", "why": "<one short sentence>"}}'
)


def _models_block(models: Any) -> str:
    return "\n".join(f"- {m.get('id')} -- {m.get('description') or '(no description)'}" for m in models or []) or "(none)"


def _previous_block(previous: Any) -> str:
    if not isinstance(previous, dict) or not previous:
        return "(none yet)"
    return ", ".join(f"{role}: {previous.get(role)}" for role in ROLES)


def prompt_rung_assign(input: Any, context: Any) -> str:
    return _PROMPT.format(models=_models_block(input.get("models")), previous=_previous_block(input.get("previous")))


def verify_rung_assign(input: Any, output: Any) -> Optional[str]:
    ids = {str(m.get("id")) for m in input.get("models") or []}
    chosen = [output.get(role) for role in ROLES]
    for role, model in zip(ROLES, chosen):
        if not isinstance(model, str) or model not in ids:
            return f'"{role}" must be one of the listed ids'
    if len(set(chosen)) != len(chosen):
        return "the three rungs must be three different models"
    if not str(output.get("why") or "").strip():
        return '"why" must say in one sentence why'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            RUNG_ASSIGN, "1",
            "Chooses the cheap, main and strongest Codex models of the ladder from the descriptions in Codex's model list.",
            input_schema=_object(
                {
                    "models": {"type": "array", "items": {"type": "object"}},
                    "previous": {"type": ["object", "null"]},
                },
                required=["models"],
            ),
            output_schema=_object({"cheap": _STRING, "main": _STRING, "strong": _STRING, "why": _STRING}),
            build_prompt=prompt_rung_assign, verify=verify_rung_assign,
        ),
    ]
