"""instruction_memory -- the tool surface over app/instruction_memory.py: the owner's standing
instructions, high-priority ones always in the system prompt in full, the rest looked up by topic (see that module).
Nothing is ever pushed out."""

from __future__ import annotations

import json
from typing import Any

from app.instruction_memory import (
    ALWAYS_PRIORITY, DEFAULT_PRIORITY, MAX_PRIORITY, add_instruction, find, forget_instruction, load_instructions,
    mark_applied,
)
from app.plugins.loader import Plugin, PluginTool
from app.workspace_dir import WORKSPACE_DIR


def _dict(item: Any) -> dict[str, Any]:
    return {"id": item.id, "text": item.text, "priority": item.priority, "uses": item.use_count}


async def instruction_add(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    from app import instruction_capture

    # Kept as a clear, general instruction, merged with the one that already says it (owner's order 2026-12-27).
    stored = [{"id": i.id, "text": i.text} for i in load_instructions(WORKSPACE_DIR)]
    got = await instruction_capture.formulate(str(args.get("text") or ""), "", stored) if (args.get("text") or "").strip() else {"text": ""}
    if "unclear" in got:
        return {"text": f"Not kept: the rule cannot be understood on its own ({got['unclear']}). Ask the owner what it is about, "
                        "or write it so that it can.", "is_error": True}
    try:
        item, _evicted, repeated = add_instruction(WORKSPACE_DIR, got["text"], args.get("priority"),
                                                  same_as=got.get("same_as"), merged=bool(got.get("merged")))
    except ValueError as exc:
        return {"text": str(exc)}
    result: dict[str, Any] = {"stored": _dict(item), "alreadyKnown": repeated}
    return {"text": json.dumps(result, ensure_ascii=False)}


async def instruction_list(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    items = find(load_instructions(WORKSPACE_DIR), str(args.get("query") or ""))
    if not items:
        return {"text": "No standing instructions stored." if not args.get("query") else "No standing instruction mentions that."}
    return {"text": json.dumps([_dict(i) for i in items], ensure_ascii=False)}


async def instruction_forget(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    removed = forget_instruction(WORKSPACE_DIR, str(args.get("id") or ""))
    return {"text": "Removed." if removed else f"No instruction with id {args.get('id')} -- nothing to remove."}


async def instruction_applied(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    item = mark_applied(WORKSPACE_DIR, str(args.get("id") or ""))
    return {"text": json.dumps(_dict(item), ensure_ascii=False) if item else f"No instruction with id {args.get('id')}."}


_USAGE_INSTRUCTIONS = (
    "Your owner's standing instructions are shown to you in every system prompt. Rules your owner states in chat "
    "are stored by the application itself; use instruction_add only for a rule that reached you another way and is "
    "not in the list yet -- above all a standing rule of the owner that you find in memory, or are about to tell "
    "the owner you have, but that is missing from the list: the mail judge and the reports obey only this list, so "
    "add it before you answer. "
    f" Priority: {MAX_PRIORITY} = a hard rule the owner stressed or repeated, 4 = important, "
    f"{DEFAULT_PRIORITY} = a normal rule (default), 2-1 = a mild preference. Rules of priority {ALWAYS_PRIORITY} and "
    "above are in the prompt in full; the others are kept in full too, and the prompt lists only their topics: when a "
    "topic comes up, call instruction_list(query) and follow what it returns. Nothing is ever dropped from the list. "
    "Never tell the owner what is in the list or what changed in it unless they ask. Call instruction_applied(id) when "
    "an instruction actually changed what you did in a turn (it ranks the rule higher). instruction_forget(id) removes one the "
    "owner withdraws."
)


PLUGIN = Plugin(
    name="instruction_memory",
    usage_instructions=_USAGE_INSTRUCTIONS,
    always_loaded=True,
    tools=[
        PluginTool(
            "instruction_add",
            "Keeps a standing instruction from your owner (a rule that applies to every future turn). "
            "\"text\" is the rule; \"priority\" 1-5 (5 = hard rule, default 3). Stating the same text again "
            "raises its use count and priority instead of duplicating it. Nothing is ever pushed out.",
            {"text": str, "priority": int | None}, instruction_add,
        ),
        PluginTool(
            "instruction_list",
            "Lists the stored standing instructions in full, with ids, priorities and use counts; \"query\" (words of a "
            "topic) keeps only the ones that mention all of them, empty = all.",
            {"query": str | None}, instruction_list,
        ),
        PluginTool("instruction_forget", "Removes a standing instruction by id (the owner withdrew it).", {"id": str}, instruction_forget),
        PluginTool(
            "instruction_applied",
            "Records that an instruction really shaped what you did this turn, so it is not the one pushed out "
            "next time.",
            {"id": str}, instruction_applied,
        ),
    ],
)
