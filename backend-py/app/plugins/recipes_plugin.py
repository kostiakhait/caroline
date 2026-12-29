"""recipe_get: the whole of a saved method (app/recipes.py). The message gets the digest of a long recipe with its id; this
gives all of it (owner's order 2026-12-29: a method is never cut; two levels, the digest and the whole)."""

from __future__ import annotations

from typing import Any

from app import recipes
from app.plugins.loader import Plugin, PluginTool
from app.workspace_dir import WORKSPACE_DIR


async def recipe_get(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    recipe_id = str(args.get("id") or "").strip()
    if not recipe_id:
        return {"text": "Give id: the recipe id the message named.", "is_error": True}
    recipe = recipes.get(WORKSPACE_DIR, recipe_id)
    if recipe is None:
        return {"text": f"No saved recipe with id {recipe_id}.", "is_error": True}
    return {"text": f"Request it came from: {recipe['request']}\n\nMethod:\n{recipe['method']}"}


PLUGIN = Plugin(
    name="recipes",
    description="The whole of a saved method of an earlier task",
    tools=[
        PluginTool(
            name="recipe_get",
            description=(
                "Gives the whole of a saved method of an earlier task like the current one. The message shows only the "
                "beginning of a long one, with its recipe id; call this with that id when the method fits what is asked now."
            ),
            input_schema={"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
            handler=recipe_get,
        ),
    ],
)
