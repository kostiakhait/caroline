"""Which machine this installation is (owner, 2026-12-27: one account, Caroline on several machines).

Her state is shared through the server (app/state_sync.py); what is done at a moment -- a reminder firing, a calendar
alarm, a question to the owner -- is done by one machine only: the one the record was made on, its "machine".
A record without one was made here before it was synchronised. The id is this installation's own, made once and
never copied: it is in no mirror and no backup (settings_mirror.py, vault_backup.py list their files by name)."""

from __future__ import annotations

import json
import os
import socket
import uuid
from pathlib import Path
from typing import Any

FILE = "machine-id.json"
FIELD = "machine"

_cache: dict[str, str] = {}


def machine_id(workspace_dir: str) -> str:
    key = str(workspace_dir)
    if key in _cache:
        return _cache[key]
    path = Path(workspace_dir) / FILE
    try:
        value = str(json.loads(path.read_text(encoding="utf-8")).get("id") or "")
    except (OSError, ValueError, AttributeError):
        value = ""
    if not value:
        value = uuid.uuid4().hex
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"id": value, "host": socket.gethostname()}) + "\n", encoding="utf-8")
        tmp.replace(path)
    _cache[key] = value
    return value


def host(workspace_dir: str) -> str:
    """The machine's name as the owner sees it on other devices (its computer name). On a phone RoCat gives the name the
    owner set (CAROLINE_DEVICE_NAME), current at every start: Android has no host name of its own ("localhost")."""
    device = os.environ.get("CAROLINE_DEVICE_NAME", "").strip()
    if device:
        return device
    machine_id(workspace_dir)
    try:
        name = str(json.loads((Path(workspace_dir) / FILE).read_text(encoding="utf-8")).get("host") or "")
    except (OSError, ValueError, AttributeError):
        name = ""
    return name or socket.gethostname()


def is_mine(workspace_dir: str, record: dict[str, Any]) -> bool:
    """Whether this machine is the one that acts on the record."""
    owner = record.get(FIELD)
    return not owner or owner == machine_id(workspace_dir)
