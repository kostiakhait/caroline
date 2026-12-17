"""The user's Dropbox for the akinakes Dropbox role (AGENT_ROLE=dropbox): list a folder and read a file, with the access
token of the person who asked, which auth_svc keeps for them (Settings -> Integrations -> Dropbox). The Dropbox calls are
the old agent's own code (agents/dropbox_agent/file_ops.py, kept in the image at AKINAKES_DROPBOX_DIR). Not loaded in
any other role."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
from typing import Any

import httpx

from app.plugins.loader import Plugin, PluginTool

MAX_READ_CHARS = 20000


def _file_ops() -> Any:
    path = os.path.join(os.environ.get("AKINAKES_DROPBOX_DIR") or "/app/akinakes_dropbox", "file_ops.py")
    spec = importlib.util.spec_from_file_location("akinakes_dropbox_file_ops", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _failure(text: str) -> dict[str, Any]:
    return {"is_error": True, "content": [{"type": "text", "text": text}]}


def _asker() -> str:
    from app import akinakes_channel as ch

    payload = (ch._pending.get(ch.session_chain_id("")) or {}).get("payload") or {}
    return str(payload.get("asked_by") or payload.get("user_uid") or payload.get("sender_uid") or "")


async def _token(email: str) -> str:
    base = (os.environ.get("AUTH_SVC_URL") or "").rstrip("/")
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{base}/integrations/dropbox/token", headers={
            "x-internal-secret": os.environ.get("INTERNAL_API_SECRET", "akinakes-internal-secret"), "x-agent-email": email})
    if resp.status_code == 403:
        raise PermissionError("Dropbox is not connected for this person: Settings -> Integrations -> Dropbox.")
    if resp.status_code != 200:
        raise PermissionError(f"The Dropbox token could not be fetched ({resp.status_code}).")
    return resp.json().get("access_token") or ""


async def _with_token() -> tuple[str, str]:
    who = _asker()
    if not who:
        raise PermissionError("Nobody is known to have asked this, so there is no Dropbox to open.")
    return who, await _token(who)


async def dropbox_list_folder(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    try:
        _, token = await _with_token()
        result = await asyncio.to_thread(_file_ops().list_folder, token, str(args.get("path") or "/"))
    except (PermissionError, FileNotFoundError) as exc:
        return _failure(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _failure(f"Dropbox error: {exc}")
    return {"text": json.dumps(result, ensure_ascii=False, indent=2)}


async def dropbox_read_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    try:
        _, token = await _with_token()
        content, name, content_type = await asyncio.to_thread(_file_ops().download_file, token, str(args.get("path") or ""))
    except (PermissionError, FileNotFoundError) as exc:
        return _failure(str(exc))
    except Exception as exc:  # noqa: BLE001
        return _failure(f"Dropbox error: {exc}")
    if b"\x00" in content[:2000]:
        return {"text": json.dumps({"file": name, "type": content_type, "bytes": len(content), "note": "A binary file: its text cannot be shown."})}
    text = content.decode("utf-8", errors="replace")
    return {"text": json.dumps({"file": name, "truncated": len(text) > MAX_READ_CHARS, "content": text[:MAX_READ_CHARS]}, ensure_ascii=False)}


PLUGIN = None if (os.environ.get("AGENT_ROLE") or "").strip() != "dropbox" else Plugin(
    name="akinakes_dropbox", description="The asking person's Dropbox: list a folder, read a file", always_loaded=True,
    tools=[
        PluginTool(name="dropbox_list_folder", description="The files and folders of a Dropbox folder of the person who asked (path \"/\" is the root).",
                   input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": []}, handler=dropbox_list_folder),
        PluginTool(name="dropbox_read_file", description="The text of a file in the person's Dropbox, by its path (as list_folder shows it).",
                   input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}, handler=dropbox_read_file),
    ])
