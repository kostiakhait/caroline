"""Delta Chat of the person at the RoCat that hosts her: the same account and chats they see, reached on RoCat's
control port (CAROLINE_ROCAT_CONTROL, _TOKEN). Messages are end-to-end encrypted between devices; what she reads
goes to a language model on a server, so an owner's chat is read only after he allows it (delta_allow_reading).
account: "owner" is the owner's Delta Chat, "self" your own."""

from __future__ import annotations

import base64
import base64
import json
from pathlib import Path
from typing import Any

from app import delta_chat, send_permissions
from app.context_cap import truncate
from app.delta_chat import may_read as _allowed
from app.plugins.loader import Plugin, PluginTool
from app.workspace_dir import WORKSPACE_DIR

DEFAULT_ACCOUNT = "self"


def _who(args: dict[str, Any]) -> str:
    account = args.get("account") or DEFAULT_ACCOUNT
    return account if account in delta_chat.PREFIX else DEFAULT_ACCOUNT


async def _ask(args: dict[str, Any], path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    return await delta_chat.ask(_who(args), path, body)


def _readable(args: dict[str, Any], chat: int) -> bool:
    return _who(args) == "self" or _allowed(chat)


def _json(value: Any) -> dict[str, Any]:
    text = json.dumps(value, ensure_ascii=False)
    window, note = truncate(text)
    return {"text": text if note is None else window + "\n\n[... truncated]"}


async def delta_list_chats(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    status = await _ask(args, "status")
    if not status.get("address"):
        return {"text": "There is no Delta Chat address yet: delta_setup makes one."}
    out = []
    for c in (await _ask(args, "chats", {}))["chats"]:
        if c.get("kind") != "ChatListItem":
            continue
        entry = {"chat": c["id"], "name": c.get("name"), "unread": c.get("freshMessageCounter"), "first_contact": c.get("isContactRequest")}
        if _readable(args, c["id"]):
            entry["last"] = c.get("summaryText2")
        out.append(entry)
    return _json({"address": status["address"], "chats": out})


_ASK_LEAVE = ('The owner has not allowed reading this chat. Ask him, then record it with delta_allow_reading '
              'with this chat and his words.')


async def delta_get_messages(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    chat = int(args.get("chat") or 0)
    if not _readable(args, chat):
        return {"text": _ASK_LEAVE, "is_error": True}
    messages = (await _ask(args, "messages", {"chat": chat, "limit": int(args.get("limit") or 40)}))["messages"]
    return _json([{"msg": m["id"], "from": "me" if m.get("fromId") == 1 else (m.get("sender") or {}).get("displayName"),
                   "address": (m.get("sender") or {}).get("address"), "time": m.get("timestamp"), "text": m.get("text"),
                   "file": m.get("fileName")} for m in messages])


async def delta_allow_reading(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    chat, allowed = int(args.get("chat") or 0), args.get("allowed") is not False
    if not chat:
        return {"text": "chat is required.", "is_error": True}
    # Allowing needs the owner's own words; taking it back does not.
    if allowed:
        from app.plugins.send_permissions_plugin import _tabs

        if not send_permissions.owner_said(WORKSPACE_DIR, _tabs(), str(args.get("quote") or "")):
            return {"text": "Not recorded: quote the owner's own words, as they typed them, allowing you to read this chat.", "is_error": True}
    delta_chat.set_readable(chat, allowed)
    return {"text": "You may read this chat now." if allowed else "You no longer read this chat."}


async def delta_owner_address(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    from app.plugins.send_permissions_plugin import _tabs

    address = str(args.get("address") or "").strip()
    if "@" not in address or not send_permissions.owner_said(WORKSPACE_DIR, _tabs(), str(args.get("quote") or "")):
        return {"text": "Not recorded: the address and the owner's own words naming it as theirs are needed.", "is_error": True}
    delta_chat.add_owner_address(address)
    return {"text": f"Messages from {address} are now the owner's word to you."}


async def delta_send_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    await _ask(args, "send", {"chat": int(args.get("chat") or 0), "text": str(args.get("text") or "")})
    return {"text": "Sent."}


async def delta_send_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    path = Path(str(args.get("path") or ""))
    if not path.is_file():
        return {"text": f"No such file: {path}", "is_error": True}
    await _ask(args, "file", {"chat": int(args.get("chat") or 0), "name": path.name,
                              "file": base64.b64encode(path.read_bytes()).decode("ascii"), "text": str(args.get("text") or "")})
    return {"text": "Sent."}


async def delta_save_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    chat, msg = int(args.get("chat") or 0), int(args.get("msg") or 0)
    if not _readable(args, chat):
        return {"text": _ASK_LEAVE, "is_error": True}
    if msg not in [m["id"] for m in (await _ask(args, "messages", {"chat": chat}))["messages"]]:
        return {"text": "That message is not of this chat.", "is_error": True}
    got = await _ask(args, "fetch", {"msg": msg})
    folder = Path(str(args.get("folder") or Path.home() / "Downloads"))
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(got["name"] or "file")
    target, n = folder / name.name, 1
    while target.exists():
        target, n = folder / f"{name.stem} ({n}){name.suffix}", n + 1
    target.write_bytes(base64.b64decode(got["data"]))
    return {"text": f"Saved to {target}"}


async def delta_setup(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return _json(await _ask(args, "setup", {"name": str(args.get("name") or "")}))


async def delta_invite(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return _json(await _ask(args, "invite", {}))


async def delta_add_contact(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return _json(await _ask(args, "join", {"link": str(args.get("link") or "")}))


async def delta_accept(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    await _ask(args, "accept", {"chat": int(args.get("chat") or 0)})
    return {"text": "Accepted."}


_ACCOUNT_DESC = ' account: "self" (default, your own Delta Chat) or "owner" (the owner\'s; what you send there goes as him).'
_A = {"account": str | None}

PLUGIN = Plugin(
    name="delta_chat",
    tools=[] if not delta_chat.available() else [
        PluginTool("delta_list_chats", "Delta Chat address and chats (ids for the other delta_ tools)." + _ACCOUNT_DESC, {**_A}, delta_list_chats),
        PluginTool("delta_get_messages", "Messages of a chat, oldest first; the owner\'s only when he allowed that chat." + _ACCOUNT_DESC,
                   {**_A, "chat": int, "limit": int | None}, delta_get_messages),
        PluginTool("delta_allow_reading", "Record that the owner allows (quote: his words) or no longer allows you to read one of his chats.",
                   {"chat": int, "quote": str | None, "allowed": bool | None}, delta_allow_reading),
        PluginTool("delta_owner_address", "Record another Delta Chat address of the owner (his phone's), with his words: what comes from it is his instruction.",
                   {"address": str, "quote": str}, delta_owner_address),
        PluginTool("delta_send_message", "Send a text into a chat. Write only what you know to be true." + _ACCOUNT_DESC,
                   {**_A, "chat": int, "text": str}, delta_send_message),
        PluginTool("delta_send_file", "Send a file of this computer into a chat." + _ACCOUNT_DESC,
                   {**_A, "chat": int, "path": str, "text": str | None}, delta_send_file),
        PluginTool("delta_save_file", "Save the file of a message to a folder, Downloads by default." + _ACCOUNT_DESC,
                   {**_A, "chat": int, "msg": int, "folder": str | None}, delta_save_file),
        PluginTool("delta_setup", "Make the Delta Chat address (once)." + _ACCOUNT_DESC, {**_A, "name": str}, delta_setup),
        PluginTool("delta_invite", "A link a Delta Chat person opens to write to this account." + _ACCOUNT_DESC, {**_A}, delta_invite),
        PluginTool("delta_add_contact", "Take a Delta Chat invite link and open the chat with that person." + _ACCOUNT_DESC,
                   {**_A, "link": str}, delta_add_contact),
        PluginTool("delta_accept", "Accept a person who wrote for the first time." + _ACCOUNT_DESC, {**_A, "chat": int}, delta_accept),
    ],
)
