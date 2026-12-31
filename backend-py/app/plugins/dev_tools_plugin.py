"""Blender, Unreal Engine and the Ferret skill library of a desktop Caroline (app/dev_tools.py, app/ferret_skills.py)."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from app import desktop_host, dev_tools, ferret_skills
from app.plugins.loader import Plugin, PluginTool
from app.workspace_dir import WORKSPACE_DIR

_blender_lock = asyncio.Lock()


def _not_here() -> dict[str, Any]:
    return {"text": "This Caroline does not run on the user's own computer: nothing is installed from here.", "is_error": True}


async def blender_ensure(_args: dict[str, Any], report_progress: Any) -> dict[str, Any]:
    if not desktop_host.is_desktop():
        return _not_here()
    async with _blender_lock:
        exe = await asyncio.to_thread(dev_tools.find_blender)
        if exe:
            os.environ.setdefault("FERRET_BLENDER", exe)   # the Ferret command line's Blender jobs (ferret aircraft)
            return {"text": f"Blender is here: {exe}"}
        loop = asyncio.get_running_loop()
        try:
            exe = await asyncio.to_thread(dev_tools.install_blender,
                                          lambda note: loop.call_soon_threadsafe(report_progress, note))
        except Exception as exc:  # noqa: BLE001
            return {"text": f"Blender was not installed: {exc}", "is_error": True}
    os.environ.setdefault("FERRET_BLENDER", exe)
    return {"text": f"Blender {dev_tools.BLENDER_VERSION} installed: {exe}. Tell the user it was installed."}


async def unreal_status(_args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    if not desktop_host.is_desktop():
        return _not_here()
    engines = await asyncio.to_thread(dev_tools.find_unreal)
    if not engines:
        return {"text": "No Unreal Engine on this computer. If the work needs it, offer the user to install it; if they "
                        "agree, install it yourself: use_skill(name=\"unreal-engine\")."}
    return {"text": "\n".join(f"Unreal Engine {e['version']}: {e['dir']} (commandlet: {e['editorCmd']})" for e in engines)}


async def ferret_skills_update(_args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    if not desktop_host.is_desktop():
        return _not_here()
    try:
        result = await ferret_skills.update(WORKSPACE_DIR)
    except Exception as exc:  # noqa: BLE001
        return {"text": f"The Ferret skills were not updated: {exc}", "is_error": True}
    return {"text": ("Updated" if result["updated"] else "Already the latest") + f": {result['count']} Ferret skills."}


PLUGIN = Plugin(
    name="dev-tools",
    description="Blender (installed when needed), Unreal Engine, the Ferret engine's skills",
    tools=[
        PluginTool(
            name="blender_ensure",
            description="The path of Blender on this computer; downloads and installs it first when there is none "
                        "(about 400 MB). Call it before any Blender work.",
            input_schema={},
            handler=blender_ensure,
        ),
        PluginTool(
            name="unreal_status",
            description="The Unreal Engine installs on this computer (version, folder, commandlet).",
            input_schema={},
            handler=unreal_status,
        ),
        PluginTool(
            name="ferret_skills_update",
            description="Takes the newest Ferret engine skills from ferret3d.com now (it also happens every hour by itself).",
            input_schema={},
            handler=ferret_skills_update,
        ),
    ],
)
