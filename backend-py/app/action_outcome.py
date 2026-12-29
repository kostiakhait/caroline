"""A call that changes something is never repeated by itself; when it ends without an answer, its trace is checked.

2026-12-23, explicit instruction, after a letter went out twice (22.12, a 5.5 MB attachment): email:send took longer
than one attempt's time, sw_api._post_json sent the same command again on its own, and both copies were delivered,
while the model had called the tool once.

- Whether a tool changes something is decided by sw.tool.effect from the tool's own description
  (small_model_engine._changes_something, kept per tool) -- never by a list in the code.
- During such a call (operations.dispatch) a holder is set in this context; sw_api._post_json then makes one
  attempt only, with no repeat on a broken line, a time-out or a 502/503, and marks in the holder that the outcome
  is unknown when the line broke, the time ran out, or the gateway answered 502/504.
- An unknown outcome is checked (app/microagents/sw_action_verify.py): a read-only tool of the same plugin is
  called to look for the trace (a letter: Sent of the same mailbox), and the model gets "done, do not repeat",
  "not done, may be repeated" or "unclear, do not repeat until it is clear".
- An unclear call is kept for the tab; a later call of the same tool goes through the same check first: when the
  earlier one turns out done and the new one would do the same again, the new one is not made.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
from datetime import datetime
from typing import Any

from app.logging_setup import log_event

_CALL: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("caroline_changing_call", default=None)

# 502: the gateway lost the application's answer; 504: it stopped waiting for it -- in both the command may have run.
UNKNOWN_HTTP_STATUSES = frozenset({502, 504})

# Calls whose outcome stayed unclear, per tab: {"tool", "plugin", "args", "started"}.
_pending: dict[str, list[dict[str, Any]]] = {}


def changing_call() -> dict[str, Any] | None:
    """The holder of the changing call this code runs in, or None (a read, or no tool call at all)."""
    return _CALL.get()


def mark_unknown(holder: dict[str, Any], why: str) -> None:
    holder["unknown"] = why


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _shown_args(args: dict[str, Any]) -> str:
    shown = {k: v for k, v in (args or {}).items() if k not in ("password", "_reply_ok")}
    return json.dumps(shown, ensure_ascii=False, default=str)[:2000]


def pending_for(tab_id: str | None, tool_name: str) -> list[dict[str, Any]]:
    return [p for p in _pending.get(tab_id or "", []) if p["tool"] == tool_name]


def _keep_pending(tab_id: str | None, entry: dict[str, Any]) -> None:
    _pending.setdefault(tab_id or "", []).append(entry)


def _drop_pending(tab_id: str | None, entry: dict[str, Any]) -> None:
    items = _pending.get(tab_id or "", [])
    if entry in items:
        items.remove(entry)


def _run_agent(agent_name: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """One sw.action.* microagent run, on a worker thread (blocking). None when it could not be made."""
    from app.microagent_client import build_local_runtime, new_budget
    from app.microagents import sw_action_verify

    runtime = build_local_runtime()
    if runtime is None:
        return None
    for agent in sw_action_verify.llm_agents():
        try:
            runtime.register(agent)
        except ValueError:
            pass
    result = runtime.run(agent_name, payload, runtime.new_context(budget=new_budget()))
    if (result or {}).get("status") != "ok":
        log_event("engine", "sw_action_verify_failed", agent=agent_name, error=(result or {}).get("error"))
        return None
    return (result or {}).get("output") or None


def _plugin_tools(plugin_name: str, tab_id: str | None) -> list[Any]:
    from app.plugins.loader import discover_plugins

    for plugin in discover_plugins(tab_id):
        if plugin.name == plugin_name:
            return list(plugin.tools)
    return []


def _changes(tool: Any, tab_id: str | None) -> bool:
    from app.small_model_engine import _changes_something

    return _changes_something(tool.name, tool.description, tool.input_schema, tab_id)


async def check(tab_id: str | None, plugin_name: str, tool_name: str, args: dict[str, Any], started: str,
                new_args: dict[str, Any] | None = None) -> tuple[str, bool, str]:
    """(verdict, same_action, why) for a changing call whose answer never came: done / not_done / unclear.
    Never raises: a check that cannot be made is "unclear"."""
    try:
        tools = [t for t in _plugin_tools(plugin_name, tab_id) if t.name != tool_name]
        listing = "\n".join(f"- {t.name}: {' '.join(str(t.description).split())[:600]} "
                            f"PARAMETERS: {', '.join(sorted((t.input_schema or {}).keys())) if isinstance(t.input_schema, dict) else ''}"
                            for t in tools)
        plan = await asyncio.to_thread(_run_agent, "sw.action.check", {
            "tool": tool_name, "args": _shown_args(args), "started": started, "tools": listing or "(none)"})
        picked = next((t for t in tools if plan and t.name == plan.get("tool")), None)
        if picked is None:
            return "unclear", True, (plan or {}).get("why") or "no tool can show whether it was done"
        if await asyncio.to_thread(_changes, picked, tab_id):
            log_event("engine", "sw_action_check_refused", tool=tool_name, check_tool=picked.name)
            return "unclear", True, "the only check found would itself change something"
        check_args = dict(plan.get("args") or {})
        token = _CALL.set(None)  # the check is a read: its own requests may be repeated as usual
        try:
            found = await picked.handler(check_args, lambda _data: None)
        except Exception as exc:  # noqa: BLE001 -- a failed check settles nothing
            found = {"text": f"the check failed: {exc}"}
        finally:
            _CALL.reset(token)
        text = found.get("text") if isinstance(found, dict) and isinstance(found.get("text"), str) else json.dumps(
            found, ensure_ascii=False, default=str)
        verdict = await asyncio.to_thread(_run_agent, "sw.action.verify", {
            "tool": tool_name, "args": _shown_args(args), "started": started, "check_tool": picked.name,
            "check_args": json.dumps(check_args, ensure_ascii=False, default=str)[:1000], "found": text[:12000],
            **({"new_args": _shown_args(new_args)} if new_args is not None else {})})
        if not verdict:
            return "unclear", True, "the check could not be read"
        result = (verdict["verdict"], bool(verdict.get("same_action", True)), str(verdict.get("why") or ""))
        log_event("engine", "sw_action_verify", tool=tool_name, check_tool=picked.name, verdict=result[0],
                  same_action=result[1], why=result[2][:300])
        return result
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "sw_action_verify_failed", tool=tool_name, error=str(exc)[:300])
        return "unclear", True, "the check could not be made"


class OutcomeUnknown(RuntimeError):
    """A changing call ended without an answer, and the check did not show that it was done."""


async def before_repeat(tab_id: str | None, plugin_name: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """Before a changing call: when an earlier call of the same tool stayed unclear, check it first. Returns the
    envelope to give instead of making the call (done already, or still unclear), or None to make it."""
    for entry in list(pending_for(tab_id, tool_name)):
        verdict, same, why = await check(tab_id, plugin_name, tool_name, entry["args"], entry["started"], new_args=args)
        if verdict == "not_done":
            _drop_pending(tab_id, entry)
            continue
        if not same:
            continue
        if verdict == "done":
            _drop_pending(tab_id, entry)
            log_event(f"plugin:{plugin_name}", "operation_not_repeated_done", tool=tool_name, why=why[:300])
            return {"operation_id": "", "status": "done", "result": {"text": (
                f"ALREADY DONE: the earlier {tool_name} call with these contents was done ({why}). It is not made a "
                "second time; tell the user it is done.")}}
        log_event(f"plugin:{plugin_name}", "operation_not_repeated_unclear", tool=tool_name, why=why[:300])
        return {"operation_id": "", "status": "error", "error": (
            f"NOT DONE: it is still not known whether the earlier {tool_name} call with these contents was done ({why}). "
            "It is not repeated until that is clear: look at where it would show (for a letter, the Sent folder of "
            "that mailbox) or tell the user what is known.")}
    return None


def guard(plugin_name: str, tool_name: str, handler: Any, tab_id: str | None) -> Any:
    """The handler of a changing call: run once, and when it ends without an answer, checked."""
    async def guarded(args: dict[str, Any], report_progress: Any) -> Any:
        holder: dict[str, Any] = {"unknown": None}
        started = _now_iso()
        token = _CALL.set(holder)
        try:
            return await handler(args, report_progress)
        except Exception as exc:
            if not holder["unknown"]:
                raise
            log_event(f"plugin:{plugin_name}", "operation_outcome_unknown", tool=tool_name, why=holder["unknown"])
            _CALL.reset(token)
            token = None
            verdict, _same, why = await check(tab_id, plugin_name, tool_name, args, started)
            if verdict == "done":
                return {"text": f"DONE: the {tool_name} call went through: {why}. Do not repeat it."}
            if verdict == "not_done":
                raise OutcomeUnknown(
                    f"{tool_name} ended without an answer, and a check shows it was not done ({why}). It may be "
                    "made again.") from exc
            _keep_pending(tab_id, {"tool": tool_name, "plugin": plugin_name, "args": dict(args), "started": started})
            raise OutcomeUnknown(
                f"{tool_name} ended without an answer, and it is not known whether it was done ({why}). Do not make it "
                "again until that is clear: a repeat of the same call is checked first.") from exc
        finally:
            if token is not None:
                _CALL.reset(token)

    guarded.__name__ = getattr(handler, "__name__", "guarded")
    return guarded
