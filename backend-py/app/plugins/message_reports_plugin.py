"""message_reports -- the important incoming messages that still wait for the owner's reaction (app/message_reports.py)."""

from __future__ import annotations

from typing import Any

from app import message_reports
from app.plugins.loader import Plugin, PluginTool
from app.workspace_dir import WORKSPACE_DIR


async def messages_awaiting_reaction(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rows = message_reports.awaiting(WORKSPACE_DIR)
    if not rows:
        return {"text": "No important message waits for the owner's reaction."}
    return {"text": message_reports.report_block(WORKSPACE_DIR).strip()}


async def message_feedback(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    ids = [str(i).strip() for i in (args.get("ids") or []) if str(i).strip()]
    if not ids:
        return {"text": 'message_feedback needs "ids".', "is_error": True}
    known = message_reports.record_feedback(WORKSPACE_DIR, ids)
    unknown = sorted(set(ids) - set(known))
    text = f"{len(known)} message(s) marked as reacted to; they are not reported again."
    return {"text": text + (f" Unknown ids: {', '.join(unknown)}." if unknown else "")}


PLUGIN = Plugin(
    name="message_reports",
    tools=[
        PluginTool(
            "messages_awaiting_reaction",
            "The important incoming messenger messages the owner has not reacted to yet: each goes into every report "
            "until he reacts.",
            {}, messages_awaiting_reaction,
        ),
        PluginTool(
            "message_feedback",
            "Call when the owner reacted to important messages (answered, decided, said they are dealt with or not "
            "important): `ids` are the message ids (m-...). They stop coming back in the reports.",
            {"ids": list}, message_feedback,
        ),
    ],
)
