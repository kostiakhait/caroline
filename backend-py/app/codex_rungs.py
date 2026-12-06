"""The rungs of a Codex tab's model ladder (2026-11-28, explicit instruction).

A Codex tab climbs a ladder of models like a Claude one (app/claude_ladder.py, chat_session_mixins/ladder.py): cheap,
main, strongest. No model name and no family name is written here -- OpenAI re-releases its models under new names
again and again. The rungs are chosen from Codex's own model list (app-server `model/list`): when the list differs
from the one the rungs were chosen from, the codex.rungs.assign microagent picks them again from the models'
descriptions. The choice is kept in workspace/codex-rungs.json (one for all tabs: the list is the machine's), so it is
not asked again until the list changes, and every change of the rungs is told to the owner in the chat.

When no rungs can be chosen, the old ones stay while all of them are still in the list; when one is gone, the ladder
is off (the owner is told once per list) and the tab runs on one model.

Every rung runs with the same explicit reasoning effort, EFFORT: never Codex's own default, which differs per model."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.logging_setup import log_event

EFFORT = "medium"
STATE_NAME = "codex-rungs.json"
ASSIGN_TIMEOUT_S = 60.0
ROLE_WORDS = ("cheap", "main", "strongest")

Assign = Callable[[list[dict[str, str]], "tuple[str, ...] | None"], Awaitable["tuple[tuple[str, ...] | None, str]"]]


@dataclass
class Resolution:
    rungs: tuple[str, ...] | None     # cheapest first; None: no ladder
    note: str = ""                    # what the owner is told in the chat ("" when nothing changed)


# --- the list ----------------------------------------------------------------------

def catalog_of(models: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The models a person could pick in Codex (hidden ones left out), as {id, description}, sorted by id. The id is
    what turn/start takes as its model."""
    out = []
    for m in models or []:
        if not isinstance(m, dict) or m.get("hidden"):
            continue
        model_id = str(m.get("model") or m.get("id") or "").strip()
        if model_id:
            out.append({"id": model_id, "description": str(m.get("description") or "").strip()})
    return sorted(out, key=lambda m: m["id"])


def signature(catalog: list[dict[str, str]]) -> str:
    return json.dumps([[m["id"], m["description"]] for m in catalog], ensure_ascii=False)


def ladder(rungs: tuple[str, ...]) -> list[tuple[str, str]]:
    """The (model, what it is good for) pairs the start-rung advice is shown: the same words as the Claude ladder's."""
    from app.rung_advice import CLAUDE_LADDER

    return [(model, CLAUDE_LADDER[min(i, len(CLAUDE_LADDER) - 1)][1]) for i, model in enumerate(rungs)]


# --- the stored choice -----------------------------------------------------------------

def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / STATE_NAME


def _load(workspace_dir: str) -> dict[str, Any]:
    try:
        value = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(workspace_dir: str, state: dict[str, Any]) -> None:
    try:
        path = _path(workspace_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log_event("engine", "codex_rungs_save_failed", error=str(exc)[:200])


# --- what the owner is told ------------------------------------------------------------

def change_note(old: tuple[str, ...] | None, new: tuple[str, ...]) -> str:
    chain = " → ".join(new)
    if not old:
        return (f"Codex now works on a ladder of models, cheapest first: {chain}. A request starts on the cheapest one and "
                f"goes up only when a check finds the work unfinished. The models were chosen from the descriptions in "
                f"Codex's model list; when that list changes, I will tell you which models take their places.")
    changes = "; ".join(f"{word}: {o} → {n}" for word, o, n in zip(ROLE_WORDS, old, new) if o != n)
    return f"Codex's model list has changed, and so have the models of the ladder ({changes}). The ladder is now: {chain}."


def off_note(missing: list[str]) -> str:
    if missing:
        gone = ", ".join(missing)
        return (f"The Codex model ladder is off: {gone} is no longer in Codex's model list, and new models for the ladder "
                f"could not be chosen. Requests now run on one model, without the ladder.")
    return ("The Codex model ladder could not be set up: no models for it could be chosen from Codex's model list. "
            "Requests run on one model, without the ladder.")


# --- choosing ----------------------------------------------------------------------------

async def _assign(catalog: list[dict[str, str]], previous: tuple[str, ...] | None) -> tuple[tuple[str, ...] | None, str]:
    from app.microagents.codex_rung_assign import ROLES, RUNG_ASSIGN
    from app.plugins.voice_api import _run_local_microagent

    agent_input = {"models": catalog, "previous": dict(zip(ROLES, previous)) if previous else None}
    result = await asyncio.wait_for(
        _run_local_microagent(RUNG_ASSIGN, "app.microagents.codex_rung_assign", agent_input), timeout=ASSIGN_TIMEOUT_S,
    )
    if not result or result.get("status") != "ok":
        return None, str((result or {}).get("error") or "no local microagent runtime")
    output = result.get("output") or {}
    return tuple(str(output.get(role)) for role in ROLES), str(output.get("why") or "")


_locks: dict[int, asyncio.Lock] = {}


def _lock() -> asyncio.Lock:
    loop = id(asyncio.get_running_loop())
    if loop not in _locks:
        _locks.clear()
        _locks[loop] = asyncio.Lock()
    return _locks[loop]


async def resolve(workspace_dir: str, models: list[dict[str, Any]] | None, assign: Assign | None = None) -> Resolution:
    """The rungs for a Codex session, from Codex's model list (None: the list could not be read). Never raises."""
    async with _lock():
        state = _load(workspace_dir)
        old = tuple(state.get("rungs") or ()) or None
        if models is None:
            log_event("engine", "codex_rungs_list_unavailable", kept=list(old or ()))
            return Resolution(old)
        catalog = catalog_of(models)
        ids = {m["id"] for m in catalog}
        sig = signature(catalog)
        if old and state.get("signature") == sig and all(m in ids for m in old):
            return Resolution(old)
        try:
            chosen, why = await (assign or _assign)(catalog, old)
        except Exception as exc:  # noqa: BLE001 -- no choice: handled below like a failed one
            chosen, why = None, str(exc)[:200] or type(exc).__name__
        if chosen and len(chosen) == len(ROLE_WORDS) and len(set(chosen)) == len(chosen) and all(m in ids for m in chosen):
            _save(workspace_dir, {"signature": sig, "rungs": list(chosen), "why": why, "assigned_at": time.time()})
            log_event("engine", "codex_rungs_assigned", rungs=list(chosen), previous=list(old or ()), why=why[:300])
            return Resolution(chosen, change_note(old, chosen) if chosen != old else "")
        log_event("engine", "codex_rungs_assign_failed", error=why[:300], chosen=list(chosen or ()))
        if old and all(m in ids for m in old):
            return Resolution(old)      # not saved under the new list: the next session tries again
        note = ""
        if state.get("off_signature") != sig:
            _save(workspace_dir, {**state, "off_signature": sig})
            note = off_note([m for m in (old or ()) if m not in ids])
        return Resolution(None, note)
