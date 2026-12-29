"""Delta Chat of the RoCat that hosts her, reached on its control port (CAROLINE_ROCAT_CONTROL, _TOKEN): the owner's
account ("owner") and her own ("self"). Messages are end-to-end encrypted between devices.

Whom she obeys: only messages from the owner's own addresses -- the owner's account in this RoCat, and any other he
names to her. Everything else written to her or to him is information."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx

from app.workspace_dir import WORKSPACE_DIR

PREFIX = {"owner": "delta", "self": "delta-self"}


class DeltaError(Exception):
    pass


def available() -> bool:
    return bool(os.environ.get("CAROLINE_ROCAT_CONTROL") and os.environ.get("CAROLINE_ROCAT_CONTROL_TOKEN"))


_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def _shared_client() -> httpx.AsyncClient:
    """One client for every call. A new client builds a new SSL context (loads the Windows certificate store), which held
    the event loop for 12-39 s at a time when the watch loop asked every few seconds (797 of 810 blocks, 2026-12-17/18).
    The address is the browser's own local one, plain http: nothing here needs certificates."""
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client_loop is not loop or _client.is_closed:
        _client = httpx.AsyncClient(timeout=60.0, trust_env=False, verify=False)
        _client_loop = loop
    return _client


async def ask(account: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    if not available():
        raise DeltaError("Delta Chat is reached through the RoCat browser, which is not hosting this Caroline")
    url = f"http://{os.environ['CAROLINE_ROCAT_CONTROL']}/{PREFIX[account]}/{path}"
    headers = {"X-RoCat-Token": os.environ["CAROLINE_ROCAT_CONTROL_TOKEN"]}
    client = _shared_client()
    res = await (client.get(url, headers=headers) if body is None else client.post(url, headers=headers, json=body))
    try:
        data = res.json()
    except ValueError:
        data = {}
    if res.status_code != 200:
        raise DeltaError(data.get("error") or f"Delta Chat: HTTP {res.status_code}")
    return data


def _settings() -> Path:
    return Path(WORKSPACE_DIR) / "delta_chat.json"


def settings() -> dict[str, Any]:
    try:
        data = json.loads(_settings().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict[str, Any]) -> None:
    _settings().parent.mkdir(parents=True, exist_ok=True)
    _settings().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def may_read(chat: int) -> bool:
    """The owner's chats are read only after he allows that chat; her own are hers."""
    return chat in settings().get("readable", [])


def set_readable(chat: int, allowed: bool) -> None:
    data = settings()
    data["readable"] = [c for c in data.get("readable", []) if c != chat] + ([chat] if allowed else [])
    _save(data)


def add_owner_address(address: str) -> None:
    data = settings()
    data["owner_addresses"] = sorted(set(data.get("owner_addresses", [])) | {address.strip().lower()})
    _save(data)


async def owner_addresses() -> set[str]:
    out = {a.lower() for a in settings().get("owner_addresses", [])}
    try:
        mine = (await ask("owner", "status")).get("address")
    except (DeltaError, httpx.HTTPError):
        mine = None
    if mine:
        out.add(mine.lower())
    return out


async def introduce() -> None:
    """Her address exists and is a contact of the owner's account, so that he finds her among his chats."""
    own = await ask("self", "status")
    if not own.get("address"):
        await ask("self", "setup", {"name": "Caroline"})
    data = settings()
    if data.get("introduced") or not (await ask("owner", "status")).get("address"):
        return
    link = (await ask("self", "invite", {}))["link"]
    await ask("owner", "join", {"link": link})
    data["introduced"] = True
    _save(data)
