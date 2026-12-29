"""Competition between agents of a room (Architecture 4.4): the same task goes to several agents, their results are
compared, one is chosen. How it is chosen is the secretary's decision: by an evaluator agent it gives the results to, by
the people of the room (akinakes_people), or by the acceptance history kept here. This module keeps that history: who
competed and who was chosen, in a file that survives restarts. Nothing here judges a result."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

HOW = ("evaluator", "people", "history")


def _path() -> Path:
    return Path(os.environ.get("AKINAKES_STATE_DIR") or "/workspace/akinakes_state") / "competition_history.json"


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record(task_type: str, entrants: list[str], winner: str, how: str, reason: str) -> None:
    data = _load()
    stats = data.setdefault("agents", {})
    for uid in entrants:
        row = stats.setdefault(uid, {}).setdefault(task_type, {"competed": 0, "won": 0})
        row["competed"] += 1
        if uid == winner:
            row["won"] += 1
    data.setdefault("log", []).append({"at": time.time(), "task_type": task_type, "entrants": entrants, "winner": winner,
                                       "how": how, "reason": reason})
    data["log"] = data["log"][-200:]
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def history(task_type: str, uids: list[str]) -> dict[str, dict[str, Any]]:
    """For each agent: how often it competed on this task and how often its result was chosen."""
    stats = _load().get("agents") or {}
    out = {}
    for uid in uids:
        row = (stats.get(uid) or {}).get(task_type) or {"competed": 0, "won": 0}
        out[uid] = {**row, "acceptance": round(row["won"] / row["competed"], 2) if row["competed"] else None}
    return out
