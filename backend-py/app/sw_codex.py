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


def provider_overrides() -> list[str]:
    """Codex config: the provider and the cheapest rung as the model a session starts on."""
    provider = (
        f'model_providers.{PROVIDER}={{name="SquirrelWisdom",base_url="{BASE_URL}",wire_api="responses",'
        f'env_key="{KEY_ENV}",requires_openai_auth=false,supports_websockets=false}}'
    )
    return [provider, f'model_provider="{PROVIDER}"']
