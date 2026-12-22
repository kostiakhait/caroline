"""SW mode on Codex (2026-12-18, the owner's order).

A tab in SW mode runs Codex, like an OpenAI tab, but its models are not the person's own: Codex talks to SquirrelWisdom's
/v1/responses (reforce API/Api2ResponsesProxy.py), which calls OpenRouter and charges the person's PIA wallet. The
credential is the usual "<CAROLINE_SW_KEY>.<session>" token of app/model_key_provisioning.py, handed to Codex in KEY_ENV.

The ladder is fixed (the owner chose the models; Codex's own model list does not apply to this provider), cheapest first,
and the verifier of the ladder has its own model, chosen with evals/verifier_eval.py.

ON = False brings back the old SW engine (app/small_model_engine.py) everywhere: every place that means "the old engine
runs this tab" asks small_model(), not the mode itself."""

from __future__ import annotations

ON = True

RUNGS: tuple[str, ...] = (
    "deepseek/deepseek-v4.1-flash-1017",   # cheapest (2026-12-18: cheaper per call than the plain V4.1 Flash, 36/36 as the verifier)
    "deepseek/deepseek-v4-pro-0813",   # strong (2026-12-18: a third of the price of the top one on a mail check)
    "moonshotai/kimi-k3.1-pro",        # strongest
)
# What each rung is for, as the start-rung advice reads it (one line per rung, in the same order).
GOOD_FOR: tuple[str, ...] = (
    "fast and cheap; small talk, lookups, routine errands and routine multi-step tool work",
    "strong; reading documents and correspondence, careful answers, work the cheap rung did not finish",
    "strongest; high-stakes judgement, long documents, legal/medical/financial reasoning",
)
VERIFIER = "deepseek/deepseek-v4.1-flash-1017"
# The narrator of SW on Codex, the spoken one and the one in the chat (the owner's choice, 2026-12-18: the cheapest model of his list).
NARRATOR = "z-ai/glm-5.3-flash"

BASE_URL = "https://www.squirrelwisdom.com/v1"
PROVIDER = "sw"
KEY_ENV = "CAROLINE_SW_MODEL_KEY"


def small_model(mode: str | None) -> bool:
    """The tab is answered by the old SW engine (small_model_engine)."""
    return mode == "sw" and not ON


def on_codex(mode: str | None) -> bool:
    """The tab is SW and runs on Codex through SquirrelWisdom."""
    return mode == "sw" and ON


# Codex's own base instructions are those of a coding agent in a terminal (21 thousand characters), sent with every call and
# again, whole, at every change of model in a thread (<model_switch>). In SW its shell, patch and browser tools are off and
# Caroline's own instructions say who she is: this short text takes their place (2026-12-18, the owner's order to make tasks
# an order of magnitude cheaper).
BASE_INSTRUCTIONS = (
    "You are the model working underneath Caroline, a personal secretary. The developer instructions that follow say who you "
    "are to the user and how you work: follow them. Use only the tools you are given; never invent a result of a tool. "
    "Do the task with as few tool calls as it needs, and answer in the user's language."
)
# Codex's other built-in sections: none of them applies in SW (no sandbox to describe, no apps or collaboration modes of
# Codex's own). The skills and plugin sections are no session settings since Codex 0.172 (they belong to the model
# catalog; Codex warned that it ignores them, 2026-12-22), so they are not passed.
SECTIONS_OFF = [
    "include_permissions_instructions=false", "include_apps_instructions=false", "include_collaboration_mode_instructions=false",
]


def instructions_overrides(codex_home: str) -> list[str]:
    """The config that replaces Codex's base instructions with BASE_INSTRUCTIONS (also at a change of model) and drops the
    sections SW does not use."""
    import os

    path = os.path.join(codex_home, "caroline-sw-instructions.md")
    try:
        with open(path, encoding="utf-8") as f:
            same = f.read() == BASE_INSTRUCTIONS
    except OSError:
        same = False
    if not same:
        with open(path, "w", encoding="utf-8") as f:
            f.write(BASE_INSTRUCTIONS)
    return [f'model_instructions_file="{path.replace(chr(92), "/")}"', *SECTIONS_OFF]


def provider_overrides() -> list[str]:
    """Codex config: the provider and the cheapest rung as the model a session starts on."""
    provider = (
        f'model_providers.{PROVIDER}={{name="SquirrelWisdom",base_url="{BASE_URL}",wire_api="responses",'
        f'env_key="{KEY_ENV}",requires_openai_auth=false,supports_websockets=false}}'
    )
    return [provider, f'model_provider="{PROVIDER}"']
