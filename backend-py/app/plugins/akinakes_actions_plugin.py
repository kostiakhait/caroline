"""The actions of the old akinakes chat agents (agent_lib/actions: users and ACL, workspaces, projects, teams, rooms,
documents, images, UI commands, agents and their skills, the task planner) as tools of a Caroline role. The old agents
reached them through skill files and an LLM that picked a command; here the model of the turn calls them directly, and
the functions are the same code the old agents ran (owner, 2026-12-03: "their skills' actions become tools").

Only in a role started with AKINAKES_ACTIONS (a comma list of the action modules it gets, set per role in
docker-compose.caroline.yml), so no other Caroline user and no other akinakes role has these tools. The functions take
the caller's email: it is always the person who asked in the room, never an argument the model can choose.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import os
import sys
from typing import Any, Callable

from app.plugins.loader import Plugin, PluginTool

ALLOWED_MODULES = ("users", "workspaces", "projects", "teams", "rooms", "documents", "images", "ui", "agents", "skills",
                   "task_planner", "mcp", "coder")
# Functions that are helpers of the modules, not actions for a model.
HIDDEN = {"is_admin", "get_sections", "format_tree", "complete_json", "classify_plan", "decompose_steps", "decompose_task"}
# The planner's own model calls (draft, verify, refine) are the role's model now; what stays is saving the plan.
PRIVATE_ACTIONS = {"task_planner": ("_create_plan_document",)}
FROM_REQUEST = {"caller_email", "room_id"}  # filled from the request, not asked of the model (room_id: not in "rooms",
# whose functions name the room they act on)
MAX_TEXT_CHARS = 20000


def _lib_dir() -> str:
    return os.environ.get("AKINAKES_LIB_DIR") or "/app"


def enabled() -> list[str]:
    wanted = [m.strip() for m in (os.environ.get("AKINAKES_ACTIONS") or "").split(",") if m.strip()]
    return [m for m in wanted if m in ALLOWED_MODULES]


def _load(module: str) -> Any:
    if _lib_dir() not in sys.path:
        sys.path.insert(0, _lib_dir())
    return importlib.import_module(f"agent_lib.actions.{module}")


def _json_type(annotation: Any) -> dict[str, Any]:
    text = str(annotation)
    if "bool" in text:
        return {"type": "boolean"}
    if "int" in text:
        return {"type": "integer"}
    if "list" in text or "List" in text:
        return {"type": "array", "items": {"type": "string"}}
    if "dict" in text:
        return {"type": "object"}
    return {"type": "string"}


def _from_request(module: str, name: str) -> bool:
    if module == "mcp" and name == "agent_uid":
        return True  # the role's own uid
    return name in FROM_REQUEST and not (module == "rooms" and name == "room_id")


def schema_of(fn: Callable[..., Any], module: str = "") -> tuple[dict[str, Any], list[str]]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for name, p in inspect.signature(fn).parameters.items():
        if p.kind == p.VAR_POSITIONAL:
            continue
        if p.kind == p.VAR_KEYWORD:
            properties[name] = {"type": "object", "description": "The fields to change, by name."}
            continue
        if _from_request(module, name):
            continue
        properties[name] = _json_type(p.annotation)
        if p.default is p.empty:
            required.append(name)
    return properties, required


def _request_context() -> tuple[str, str]:
    """The person who asked and the room it was asked in, from the request this turn is working on."""
    from app import akinakes_channel as ch

    chain_id = ch.session_chain_id("")
    payload = (ch._pending.get(chain_id) or {}).get("payload") or {}
    who = payload.get("asked_by") or payload.get("user_uid") or payload.get("sender_uid") or ""
    return str(who), str(payload.get("room_id") or "")


def _tool_for(module_name: str, fn: Callable[..., Any]) -> PluginTool:
    params = inspect.signature(fn).parameters
    properties, required = schema_of(fn, module_name)
    var_kw = next((n for n, p in params.items() if p.kind == p.VAR_KEYWORD), None)

    async def handler(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
        who, room = _request_context()
        call = {k: v for k, v in args.items() if k in params and k != var_kw}
        if var_kw and isinstance(args.get(var_kw), dict):
            call.update(args[var_kw])
        if module_name == "mcp" and "agent_uid" in params:
            call["agent_uid"] = os.environ.get("AGENT_UID", "")
        if "caller_email" in params:
            if not who:
                return {"is_error": True, "content": [{"type": "text", "text": "Nobody is known to have asked this, so there is no one to act for."}]}
            call["caller_email"] = who
        if "room_id" in params and module_name != "rooms" and not call.get("room_id"):
            call["room_id"] = room
        try:
            result = await asyncio.to_thread(fn, **call)
        except Exception as exc:  # noqa: BLE001 -- PermissionDenied and the services' errors: the model tells the person
            return {"is_error": True, "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}]}
        text = json.dumps(result if result is not None else {"done": True}, ensure_ascii=False, indent=2, default=str)
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + "\n... (cut)"
        return {"text": text}

    doc = (inspect.getdoc(fn) or fn.__name__).strip().splitlines()[0]
    return PluginTool(name=f"{module_name}_{fn.__name__}", description=doc, handler=handler,
                      input_schema={"type": "object", "properties": properties, "required": required})


def _coder_tool() -> PluginTool:
    """Mr James Coder's sandbox, the old agent's own code (agents/james_coder/sandbox.py): a fresh Python subprocess with a
    timeout. Found in AKINAKES_CODER_DIR (the image keeps it at /app/akinakes_coder)."""
    directory = os.environ.get("AKINAKES_CODER_DIR") or "/app/akinakes_coder"
    if directory not in sys.path:
        sys.path.insert(0, directory)
    sandbox = importlib.import_module("sandbox")

    async def python_run(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
        code = str(args.get("code") or "")
        if not code.strip():
            return {"is_error": True, "content": [{"type": "text", "text": "There is no code to run."}]}
        result = await asyncio.to_thread(sandbox.run_python, code)
        return {"text": json.dumps(result, ensure_ascii=False, indent=2)}

    return PluginTool(name="python_run", handler=python_run,
                      description="Runs Python code in a fresh subprocess (single script, no files, a timeout). Returns stdout, "
                                  "stderr, exit_code and whether it timed out.",
                      input_schema={"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]})


def build_tools(modules: list[str]) -> list[PluginTool]:
    tools: list[PluginTool] = []
    for name in modules:
        if name == "coder":
            tools.append(_coder_tool())
            continue
        mod = _load(name)
        for fname, fn in inspect.getmembers(mod, inspect.isfunction):
            if fname.startswith("_") or fname in HIDDEN or fn.__module__ != mod.__name__:
                continue
            tools.append(_tool_for(name, fn))
        for private in PRIVATE_ACTIONS.get(name, ()):
            tool = _tool_for(name, getattr(mod, private))
            tool.name = tool.name.replace(f"{name}__", f"{name}_")
            tool.description = "Saves a plan as a document of the room: a title and the ordered steps, one section each. Returns the document (its id is the Plan ID)."
            tools.append(tool)
    return tools


def _plugin() -> Plugin | None:
    modules = enabled()
    if not modules:
        return None
    return Plugin(name="akinakes_actions", description="Actions of the organization's system: " + ", ".join(modules),
                  always_loaded=True, tools=build_tools(modules))


PLUGIN = _plugin()
