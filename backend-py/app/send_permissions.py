"""Soft permissions the owner gives in advance for sends in his own name (owner's order, 2026-12-02).

The rule of 2026-11-20 stands: whatever goes out under the owner's own name goes only after he saw the final text and
said yes after it. Relaxed: the owner may say in advance that some sends need no showing. Such a permission is SOFT --
given in his own words, it names a recipient, a channel, a topic, or any combination of them, and whether a send falls
under it is judged by a model (app/microagents/send_permission.py), not matched letter by letter. A send it covers goes
out without the showing; with no permission covering it, everything stays as before.

A permission is recorded only with the owner's own words quoted from a message he really typed (the dialogue record,
app/dialogue_log.py): the model cannot grant one to itself. He can withdraw any at any time.

The store is one file, send_permissions.json: {id: {recipient, channel, topic, quote, at, revoked}}."""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any, Optional

from app.logging_setup import log_event

# The owner's words must stand in a message of his from the last day.
QUOTE_WINDOW_MS = 24 * 3600 * 1000
FIELDS = ("recipient", "channel", "topic")


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "send_permissions.json"


def load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def active(workspace_dir: str) -> dict[str, Any]:
    return {k: v for k, v in load(workspace_dir).items() if not v.get("revoked")}


def owner_said(workspace_dir: str, tab_ids: list[str], quote: str, now_ms: Optional[int] = None) -> bool:
    """Whether the quote stands in a message the owner really typed (not an incoming note) in one of the tabs lately."""
    from app import dialogue_log
    from app.own_identity_gate import normalize

    wanted = normalize(quote)
    if len(wanted) < 4:
        return False
    since = (now_ms if now_ms is not None else int(time.time() * 1000)) - QUOTE_WINDOW_MS
    for tab_id in tab_ids:
        for entry in dialogue_log.read_entries(workspace_dir, tab_id):
            if (entry.get("role") == dialogue_log.USER and not dialogue_log.is_incoming(entry)
                    and int(entry.get("ms") or 0) >= since and wanted in normalize(entry.get("text") or "")):
                return True
    return False


def grant(workspace_dir: str, tab_ids: list[str], quote: str, recipient: str = "", channel: str = "", topic: str = "") -> tuple[Optional[str], str]:
    """(id, "") when recorded; (None, why not) otherwise."""
    fields = {"recipient": recipient.strip(), "channel": channel.strip(), "topic": topic.strip()}
    if not any(fields.values()):
        return None, "a permission names at least one of recipient, channel or topic."
    if not owner_said(workspace_dir, tab_ids, quote):
        return None, ("`quote` must be the owner's own words giving this permission, copied exactly from a message he "
                      "typed in the last day. Without his words no permission is recorded; ask him.")
    data = load(workspace_dir)
    permission_id = "p-" + secrets.token_hex(3)
    data[permission_id] = {**fields, "quote": quote.strip(), "at": time.time(), "revoked": False}
    _save(workspace_dir, data)
    log_event("engine", "send_permission_granted", id=permission_id, **fields)
    return permission_id, ""


def revoke(workspace_dir: str, permission_id: str) -> bool:
    data = load(workspace_dir)
    if permission_id not in data or data[permission_id].get("revoked"):
        return False
    data[permission_id]["revoked"] = True
    data[permission_id]["revoked_at"] = time.time()
    _save(workspace_dir, data)
    log_event("engine", "send_permission_revoked", id=permission_id)
    return True


def describe(permission_id: str, p: dict[str, Any]) -> str:
    parts = [f"{name}: {p[name]}" for name in FIELDS if p.get(name)]
    return f"{permission_id} -- " + "; ".join(parts) + f" (owner's words: \"{p.get('quote', '')}\")"


def channel_of(tool_name: str) -> str:
    """The channel a send tool writes in: its name's first word (telegram, whatsapp, email, companion -> sms ...)."""
    head = tool_name.split("_", 1)[0]
    return {"companion": "sms"}.get(head, head)


async def covering(workspace_dir: str, tool_name: str, message: dict[str, Any], body: str) -> Optional[str]:
    """The id of an active permission that covers this send, or None (no permission, or the judge could not run --
    then the send is shown first, as before)."""
    permissions = active(workspace_dir)
    if not permissions:
        return None
    from app.microagents.send_permission import covering_id

    recipient = ", ".join(str(message.get(k)) for k in ("to", "chat", "threadId", "channel", "groupId", "recipient")
                          if message.get(k) not in (None, "", []))
    send = {"channel": channel_of(tool_name), "recipient": recipient, "subject": str(message.get("subject") or ""),
            "text": body[:1500]}
    found = await covering_id(permissions, send)
    log_event("engine", "send_permission_checked", tool=tool_name, covered_by=found)
    return found
