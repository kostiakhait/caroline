"""send_permissions -- the owner's soft permissions, given in advance, for sends in his name without showing the text
first (app/send_permissions.py)."""

from __future__ import annotations

from typing import Any

from app import send_permissions
from app.plugins.loader import Plugin, PluginTool
from app.session_context import get_tab_id
from app.workspace_dir import WORKSPACE_DIR


def _tabs() -> list[str]:
    from app import pseudo_tab

    tab = get_tab_id() or ""
    tabs = [tab] if tab else []
    if tab and pseudo_tab.is_pseudo_tab_id(tab):
        tabs.append(pseudo_tab.real_tab_id_from_pseudo(tab))
    return tabs


async def owner_send_permission_add(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    permission_id, why = send_permissions.grant(
        WORKSPACE_DIR, _tabs(), str(args.get("quote") or ""), recipient=str(args.get("recipient") or ""),
        channel=str(args.get("channel") or ""), topic=str(args.get("topic") or ""))
    if not permission_id:
        return {"text": f"Not recorded: {why}", "is_error": True}
    p = send_permissions.load(WORKSPACE_DIR)[permission_id]
    return {"text": f"Recorded {send_permissions.describe(permission_id, p)}. Sends in the owner's name it covers go "
                    "out without showing him the text first."}


async def owner_send_permission_list(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    active = send_permissions.active(WORKSPACE_DIR)
    if not active:
        return {"text": "The owner has given no permission in advance: every send in his name is shown to him first."}
    return {"text": "\n".join(send_permissions.describe(k, v) for k, v in active.items())}


async def owner_send_permission_revoke(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    permission_id = str(args.get("id") or "").strip()
    if not send_permissions.revoke(WORKSPACE_DIR, permission_id):
        return {"text": f"No active permission {permission_id!r}.", "is_error": True}
    return {"text": f"Permission {permission_id} withdrawn: such sends are shown to the owner first again."}


PLUGIN = Plugin(
    name="send_permissions",
    tools=[
        PluginTool(
            "owner_send_permission_add",
            "Records a permission the owner gave IN ADVANCE for messages in HIS name to go without showing him the "
            "final text first. Only when the owner himself says so; it names a `recipient`, a `channel` (telegram, "
            "whatsapp, email, sms ...), a `topic`, or any combination -- fill only what he named. `quote`: his own "
            "words giving it, copied exactly from his message. Then tell him in one line what was recorded.",
            {"quote": str, "recipient": str | None, "channel": str | None, "topic": str | None}, owner_send_permission_add,
        ),
        PluginTool(
            "owner_send_permission_list",
            "The permissions the owner gave in advance for messages in his name without showing the text first.",
            {}, owner_send_permission_list,
        ),
        PluginTool(
            "owner_send_permission_revoke",
            "Withdraws one of those permissions by its id (p-...), when the owner takes it back.",
            {"id": str}, owner_send_permission_revoke,
        ),
    ],
)
