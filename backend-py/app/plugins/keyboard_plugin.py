"""windows-keyboard -- real SendInput keyboard control. Windows: in-process
via app.plugins._win32 (2026-10-24; was keyboard.exe).

Linux port (2026-10-04): in-process XTest calls via app.plugins._x11_input
instead of a native exe -- see that module's docstring for the keysym/
keycode remap it needs on this machine's own layout (confirmed live:
Russian, so plain Latin letters have no keycode at all without it).
asyncio.to_thread wraps every call for the same reason mouse_plugin.py's
Linux branch does (python-xlib itself is synchronous)."""

from __future__ import annotations

import asyncio
import sys
from typing import Any

from app.plugins.loader import Plugin, PluginTool
from app.policies import prefer_window_targeted_input_instruction

if sys.platform == "win32":
    from app.plugins import _win32 as win
else:
    from app.plugins._desktop import input_ as x11


async def type_text(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    text = args["text"]
    if sys.platform != "win32":
        await asyncio.to_thread(x11.type_text, text)
        return {"text": f"Typed {len(text)} character(s)"}
    delay_ms = args.get("delayMs")
    await asyncio.to_thread(win.type_text, text, delay_ms if delay_ms is not None else 10)
    return {"text": f"Typed {len(text)} character(s)"}


async def press_key(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    key = args["key"]
    modifiers = args.get("modifiers") or []
    combo = "+".join([*modifiers, key])
    if sys.platform != "win32":
        await asyncio.to_thread(x11.press_key, key, modifiers)
        return {"text": f"Pressed {combo}"}
    vk = win.resolve_vk(key)
    mod_vks = [win.resolve_vk(m) for m in modifiers]
    await asyncio.to_thread(win.press_combo, mod_vks, vk)
    return {"text": f"Pressed {combo}"}


async def key_down(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    key = args["key"]
    if sys.platform != "win32":
        await asyncio.to_thread(x11.key_down, key)
        return {"text": f"Holding {key} down"}
    await asyncio.to_thread(win.key_down, win.resolve_vk(key))
    return {"text": f"Holding {key} down"}


async def key_up(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    key = args["key"]
    if sys.platform != "win32":
        await asyncio.to_thread(x11.key_up, key)
        return {"text": f"Released {key}"}
    await asyncio.to_thread(win.key_up, win.resolve_vk(key))
    return {"text": f"Released {key}"}


_MAC_NOTE = (
    " This computer is a Mac: the keys of shortcuts are Cmd (copy is Cmd+C, not Ctrl+C), Option, Ctrl and Shift."
)

PLUGIN = Plugin(
    name="windows-keyboard",
    usage_instructions=prefer_window_targeted_input_instruction() + (_MAC_NOTE if sys.platform == "darwin" else ""),
    tools=[
        PluginTool(
            "type_text",
            "Types arbitrary Unicode text by injecting one keystroke per character. Newlines are sent as "
            "literal characters, which most text fields treat as Enter.",
            {"text": str, "delayMs": int | None}, type_text,
        ),
        PluginTool(
            "press_key",
            "Presses a single key, optionally combined with modifiers held down for the duration (e.g. key:'c', "
            "modifiers:['Ctrl'] for Ctrl+C). Key names: single letters/digits, or named keys like Enter, Escape, "
            "Tab, Backspace, Space, Left/Right/Up/Down, Home, End, PageUp, PageDown, Insert, Delete, F1-F24, "
            "Ctrl, Shift, Alt, Win.",
            {"key": str, "modifiers": list | None}, press_key,
        ),
        PluginTool(
            "key_down",
            "Presses a key down without releasing it. Pair with key_up to release, e.g. for holding a movement "
            "key or building a custom modifier combo across calls.",
            {"key": str}, key_down,
        ),
        PluginTool("key_up", "Releases a key previously pressed with key_down.", {"key": str}, key_up),
    ],
)
