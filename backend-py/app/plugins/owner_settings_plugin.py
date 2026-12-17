"""owner_settings -- the timings of Caroline's behaviour the owner may change in the dialogue (app/owner_settings.py)."""

from __future__ import annotations

import json
from typing import Any

from app import owner_settings
from app.plugins.loader import Plugin, PluginTool
from app.workspace_dir import WORKSPACE_DIR


async def settings_list(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return {"text": json.dumps(owner_settings.describe(WORKSPACE_DIR), ensure_ascii=False, indent=1)}


async def settings_set(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    key = str(args.get("key") or "").strip()
    if key not in owner_settings.SETTINGS:
        return {"text": f"No setting {key!r}. The settings: {', '.join(owner_settings.SETTINGS)}.", "is_error": True}
    try:
        value = owner_settings.set_value(WORKSPACE_DIR, key, args.get("value"))
    except (ValueError, TypeError) as exc:
        return {"text": f"{key}: {exc}.", "is_error": True}
    setting = owner_settings.SETTINGS[key]
    return {"text": f"{key} is now {value} ({setting.unit}): {setting.what}. It takes effect at once."}


async def settings_reset(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    key = str(args.get("key") or "").strip()
    if key not in owner_settings.SETTINGS:
        return {"text": f"No setting {key!r}.", "is_error": True}
    return {"text": f"{key} is back to its default: {owner_settings.reset(WORKSPACE_DIR, key)}."}


PLUGIN = Plugin(
    name="owner_settings",
    tools=[
        PluginTool("settings_list",
                   "Every timing of Caroline's behaviour the owner may change -- how often calendars and mailboxes are "
                   "checked, when calendar reminders and the morning digest come, how answers to her letters are "
                   "watched, how often digests and reminders of her questions come, and more -- with its current value "
                   "and its default. When the owner says he wants one of these otherwise, change it with settings_set. "
                   "(The reports themselves are reminders: their schedule is changed with update_reminder.)",
                   {}, settings_list),
        PluginTool("settings_set",
                   "Sets one of those timings to the owner's value: `key` from settings_list, `value` in its unit "
                   "(minutes lists like \"60, 15\", a time like \"07:30\", phases like \"5x12, 15x24\"). Only when the "
                   "owner asked for it. Takes effect at once.",
                   {"key": str, "value": str}, settings_set),
        PluginTool("settings_reset", "Puts one of those timings back to its default (`key`).", {"key": str}, settings_reset),
    ],
)
