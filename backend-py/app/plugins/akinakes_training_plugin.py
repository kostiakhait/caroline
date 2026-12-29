"""Training of akinakes agents (AKINAKES_TRAINER=1, agent_builder; owner, 2026-12-03: the agent that makes agents TRAINS a
plain Caroline through its own learning channels, examines it on trial tasks and corrects it, no new code or templates).

builder_teach sends task.train to one agent: the agent stores the lesson itself (instruction_add for its role and rules,
save_info for knowledge); its method memory fills from the tasks it does. builder_trial gives the agent a real task of
a type it takes, and the builder reads what came back and judges it. Not loaded in any other role."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from app import akinakes_channel as ch
from app.plugins.loader import Plugin, PluginTool

KINDS = ("instruction", "knowledge")


def _failure(exc: Exception) -> dict[str, Any]:
    return {"is_error": True, "content": [{"type": "text", "text": str(exc)}]}


def _chain(args: dict[str, Any]) -> str:
    return ch.session_chain_id(str(args.get("chain_id") or ""))


async def builder_agents(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    try:
        known = await ch._registry_agents()
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    rows = [{"uid": uid, "role": a.get("role"), "description": a.get("description"),
             "accepts": [t.get("type") for t in a.get("accepts") or []]} for uid, a in known.items()]
    return {"text": json.dumps(rows, ensure_ascii=False, indent=2)}


async def builder_create_agent(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """A new plain Caroline container, through the incubator (the only service allowed to start containers)."""
    base = (os.environ.get("INCUBATOR_URL") or "").rstrip("/")
    if not base:
        return _failure(RuntimeError("No incubator is configured: a new agent cannot be started here."))
    body = {k: args.get(k) for k in ("uid", "role", "description", "persona_name", "persona_bio", "specialization", "accepts", "actions", "scope_room")
            if args.get(k) not in (None, "", [])}
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(f"{base}/agents", json=body, headers={"X-Internal-Token": os.environ.get("INCUBATOR_TOKEN", "")})
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    if resp.status_code != 201:
        return _failure(RuntimeError(f"The incubator refused ({resp.status_code}): {resp.text[:400]}"))
    return {"text": json.dumps(resp.json(), ensure_ascii=False) + "\nStarted as a plain Caroline. It registers on the bus in a minute (builder_agents shows it); then teach it with builder_teach and try it with builder_trial."}


async def builder_teach(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    kind, content = str(args.get("kind") or ""), str(args.get("content") or "").strip()
    if kind not in KINDS or not content:
        return _failure(ValueError(f'kind must be one of {", ".join(KINDS)} and the content must not be empty.'))
    uid, chain = str(args.get("agent_uid") or ""), _chain(args)
    fields: dict[str, Any] = {"kind": kind, "content": content}
    if args.get("priority"):
        fields["priority"] = int(args["priority"])
    try:
        await ch.trainer_send(chain, uid, ch.TRAIN, fields)
        answer = await ch.trainer_wait(chain, uid, float(args.get("seconds") or 180))
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return {"text": json.dumps(answer, ensure_ascii=False, indent=2)}


async def builder_trial(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    uid, task_type, chain = str(args.get("agent_uid") or ""), str(args.get("task_type") or ""), _chain(args)
    fields = args.get("fields") or {}
    if not isinstance(fields, dict) or not task_type.startswith(("task.", "query.")):
        return _failure(ValueError('task_type must start with "task." or "query." and fields must be an object.'))
    try:
        await ch.trainer_send(chain, uid, task_type, fields)
        answer = await ch.trainer_wait(chain, uid, float(args.get("seconds") or 300))
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return {"text": json.dumps(answer, ensure_ascii=False, indent=2, default=str)}


_CHAIN = {"chain_id": {"type": "string", "description": "Optional: the request's chainId."}}
_config = ch.load_config()
PLUGIN = None if _config is None or not _config.trainer else Plugin(
    name="akinakes_training",
    description="Teach agents of the organization and try them on tasks",
    always_loaded=True,
    tools=[
        PluginTool(name="builder_agents", description="The active agents: uid, role, description and the tasks each takes.",
                   input_schema={"type": "object", "properties": {}, "required": []}, handler=builder_agents),
        PluginTool(name="builder_create_agent",
                   description="Start a new plain Caroline agent (a clean container of the organization's agent image), when no existing agent "
                               "can be taught the job. You give only its identity: uid (letters and digits), role, a one-line description, "
                               "persona_name and persona_bio, the task types it takes (accepts, optional), and action sets it may use "
                               "(actions, optional: users, workspaces, projects, teams, rooms, documents, images, ui, agents, skills, coder). "
                               "Everything it can do beyond that you teach it with builder_teach.",
                   input_schema={"type": "object", "properties": {"uid": {"type": "string"}, "role": {"type": "string"}, "description": {"type": "string"},
                                                                  "persona_name": {"type": "string"}, "persona_bio": {"type": "string"},
                                                                  "specialization": {"type": "array", "items": {"type": "string"}},
                                                                  "accepts": {"type": "array", "items": {"type": "string"}},
                                                                  "actions": {"type": "array", "items": {"type": "string"}}, "scope_room": {"type": "string"}},
                                 "required": ["uid", "role", "description", "persona_name", "persona_bio"]}, handler=builder_create_agent),
        PluginTool(name="builder_teach",
                   description="Teach one agent something to keep: kind instruction (its role, how it works, a rule; kept in every one of "
                               "its turns) or knowledge (a fact or text it should know). The agent stores it itself and answers what it "
                               "stored. Teach in small lessons; then try it with builder_trial.",
                   input_schema={"type": "object", "properties": {**_CHAIN, "agent_uid": {"type": "string"},
                                                                  "kind": {"type": "string", "enum": list(KINDS)}, "content": {"type": "string"},
                                                                  "priority": {"type": "integer", "description": "1-5 for an instruction; 5 is a hard rule."}},
                                 "required": ["agent_uid", "kind", "content"]}, handler=builder_teach),
        PluginTool(name="builder_trial",
                   description="Give an agent a real task of a type it takes (builder_agents lists them) and read what it answers. Judge the "
                               "answer yourself against what the task needs; if it falls short, teach the missing lesson and try again.",
                   input_schema={"type": "object", "properties": {**_CHAIN, "agent_uid": {"type": "string"}, "task_type": {"type": "string"},
                                                                  "fields": {"type": "object"}, "seconds": {"type": "number"}},
                                 "required": ["agent_uid", "task_type"]}, handler=builder_trial),
    ],
)
