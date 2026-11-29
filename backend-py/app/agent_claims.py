"""One owner of each item (docs/STANDING_AGENTS.md).

Several standing agents and Caroline's own main flow can reach the same thing: a mail, a chat message, a file, a
task. Whoever takes an item writes a claim keyed by the item before acting; the others read the claims, so
nothing is done twice. General, not for mail: the key is any string the claimant chooses ("mail:<message-id>",
"tg:<chat>:<message>", "file:<path>"), the same one everywhere.

The owner of a claim is "main" (Caroline's main flow) or a standing agent's id. Claims live in
workspace/claims.json and survive a restart with the agents they belong to; deleting or finishing an agent
releases all of its claims (standing_agents.delete)."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from app.logging_setup import log_event
from app import workspace_dir as _ws

MAIN = "main"
_lock = threading.RLock()


def _path() -> Path:
    return Path(_ws.WORKSPACE_DIR) / "claims.json"


def _load() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(claims: dict[str, dict[str, Any]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(claims, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def claim(key: str, owner: str, note: str = "") -> tuple[bool, str]:
    """Takes the item for `owner`. (True, owner) when it is now the owner's (new, or already his own);
    (False, current owner) when someone else holds it."""
    key = key.strip()
    if not key:
        raise ValueError("an item key is required")
    with _lock:
        claims = _load()
        held = claims.get(key)
        if held and held.get("owner") != owner:
            return False, str(held.get("owner"))
        if not held:
            claims[key] = {"owner": owner, "atIso": datetime.now().astimezone().isoformat(timespec="seconds"), "note": note[:300]}
            _save(claims)
            log_event("engine", "claim_taken", key=key, owner=owner)
        return True, owner


def release(key: str, owner: str) -> bool:
    """Gives the item up. Only the owner can: False when the item is someone else's or not held."""
    with _lock:
        claims = _load()
        held = claims.get(key.strip())
        if not held or held.get("owner") != owner:
            return False
        del claims[key.strip()]
        _save(claims)
        log_event("engine", "claim_released", key=key, owner=owner)
        return True


def release_all(owner: str) -> int:
    """All of one owner's claims (an agent that is deleted or has finished)."""
    with _lock:
        claims = _load()
        keep = {k: v for k, v in claims.items() if v.get("owner") != owner}
        gone = len(claims) - len(keep)
        if gone:
            _save(keep)
            log_event("engine", "claims_released_all", owner=owner, count=gone)
        return gone


def holder(key: str) -> str | None:
    held = _load().get(key.strip())
    return str(held.get("owner")) if held else None


def all_claims() -> dict[str, dict[str, Any]]:
    return _load()


def claims_text(exclude_owner: str | None = None, limit: int = 60) -> str:
    """The claims as lines for a prompt: what others hold, newest last."""
    rows = [(k, v) for k, v in _load().items() if v.get("owner") != exclude_owner]
    rows.sort(key=lambda kv: str(kv[1].get("atIso")))
    return "\n".join(f"- {k} -- held by {v.get('owner')} since {v.get('atIso')}" for k, v in rows[-limit:])


def current_owner() -> str:
    """The owner a claim made right now belongs to: the standing agent whose round this is, or the main flow."""
    from app import pseudo_tab, standing_agents  # local: both import modules that import this one
    from app.session_context import get_tab_id
    tab = get_tab_id() or ""
    if pseudo_tab.is_pseudo_tab_id(tab):
        activity = pseudo_tab.activity_id_from_pseudo(tab)
        if standing_agents.is_agent_activity(activity):
            return activity
    return MAIN


def mail_key(message_id: str) -> str:
    return "mail:" + message_id.strip().strip("<>").lower()


def claim_mail_reply(message_id: str | None) -> str | None:
    """A reply to a mail takes the mail for whoever answers (an agent or the main flow), so the same mail is never
    answered twice. Returns why the reply must not go (someone else holds it), or None."""
    if not message_id:
        return None
    owner = current_owner()
    ok, holder_id = claim(mail_key(message_id), owner, "answered")
    if ok:
        return None
    who = "Caroline's main dialogue" if holder_id == MAIN else f"standing agent {holder_id}"
    return f"This mail is already being handled by {who} (claim {mail_key(message_id)}); it is not answered twice."
