"""What a background activity spends: an Akinakes agent's rounds and a reminder's runs, one ledger for both
(workspace/activity_spend.json; kept from the standing agents, PLAN-AKINAKES-AGENTS section 3)."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from app import workspace_dir as _ws

_lock = threading.RLock()


def _path() -> Path:
    return Path(_ws.WORKSPACE_DIR) / "activity_spend.json"


def ledger() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict[str, Any]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def add(activity_id: str, *, rounds: int = 0, usd: float = 0.0, pia: float | None = None) -> None:
    from app import model_billing
    if pia is None:
        pia = usd * model_billing.MODEL_BILLING_MULTIPLIER * model_billing.PIA_PER_USD
    with _lock:
        data = ledger()
        row = data.setdefault(activity_id, {"rounds": 0, "usd": 0.0, "pia": 0.0})
        row["rounds"] += rounds
        row["usd"] = round(row["usd"] + max(0.0, usd), 6)
        row["pia"] = round(row["pia"] + max(0.0, pia), 2)
        row["lastAtIso"] = datetime.now().astimezone().isoformat(timespec="seconds")
        _write(data)


def rename(old_id: str, new_id: str) -> None:
    """A migrated activity keeps what it spent under its new id."""
    with _lock:
        data = ledger()
        if old_id in data:
            data[new_id] = data.pop(old_id)
            _write(data)


def note_round(activity_id: str, total_cost_usd: float | None) -> None:
    """One finished round. Claude and Codex report the round's cost in the result; the sw cascade reports 0 there and is
    counted per call by Camerlengo's charge instead (note_charge), so nothing twice."""
    add(activity_id, rounds=1, usd=float(total_cost_usd or 0.0))


def is_reminder(activity_id: str) -> bool:
    try:
        from app.plugins.scheduler_plugin import _load_reminders
        return any(r.get("id") == activity_id for r in _load_reminders())
    except Exception:  # noqa: BLE001
        return False


def note_charge(tab_id: str | None, cost_usd: float, amount_pia: float) -> None:
    """One model call charged through Camerlengo (app/model_billing.charge) in an agent's or a reminder's session."""
    from app import akinakes_agents, pseudo_tab
    if not tab_id or not pseudo_tab.is_pseudo_tab_id(tab_id):
        return
    activity_id = pseudo_tab.activity_id_from_pseudo(tab_id)
    if akinakes_agents.is_agent_activity(activity_id) or is_reminder(activity_id):
        add(activity_id, usd=cost_usd, pia=amount_pia)
