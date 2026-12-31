"""The models of Caroline's auxiliary work -- the microagents, the verifiers, the narrator, the language and speech helpers --
the same cheap ones in every mode (2026-12-19, the owner's order: what her SW mode runs on, Claude and Codex modes use too).

They ran on Camerlengo's classes: `nano` (gpt-5-nano), `mini` (gpt-5.1-codex-mini), and `ai:resolve` without a model, which
the server answers with claude-sonnet-5 (the language of the user's messages was asked of Sonnet, and the digits of every
spoken line were turned into words by it). A class's model is now named per call (microagent:call's `model`, the server keeps an
allow-list); ON = False brings every call back to what the server gives by itself."""

from __future__ import annotations

ON = True

NANO = "deepseek/deepseek-v4.1-flash-1214"     # microagents of class nano (2026-12-29: GLM 5.3 Flash was dearer than gpt-5-nano)
NARRATOR = "z-ai/glm-5.3-flash"                # the narrator, the memory search, ai:resolve "SMALL" (the owner's choice, 2026-12-18)
MINI = "deepseek/deepseek-v4.1-flash-1017"     # microagents of class mini, the verifiers, ai:resolve without a model


def for_class(model_class: str | None) -> str | None:
    """The model for a microagent class; None (the class keeps its own) for the others (alternate, large)."""
    return {"nano": NANO, "mini": MINI}.get(model_class or "") if ON else None


def verifier() -> str | None:
    return MINI if ON else None


def narrator() -> str | None:
    return NARRATOR if ON else None


def resolve_default() -> str | None:
    """For an `ai:resolve` that names no model."""
    return MINI if ON else None
