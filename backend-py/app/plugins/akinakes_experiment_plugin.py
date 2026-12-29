"""Experiment runs as documents (AGENT_ROLE=experiments, DOCUMENT_SERVICE_URL set), as the old ExperimentAgent kept them
(agents/experiments/experiment_agent.py): a run is a child document of the plan document, its parameters and result are
sections, its status is a tag, and each step is announced on the bus as an event for the audit trail. Not loaded in any
other role."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from app.plugins.document_service_plugin import TIMEOUT_S, _base, _failure, _reply, _tool
from app.plugins.loader import Plugin

AGENT_UID = (os.environ.get("AGENT_UID") or "").strip() or "experimentAgent"


async def _announce(event_type: str, **fields: Any) -> None:
    from app import akinakes_channel as ch

    chain_id = ch.session_chain_id("")
    await ch._publish(ch.make_message(AGENT_UID, event_type, chain_id=chain_id, **fields))


async def _doc(client: httpx.AsyncClient, doc_id: str) -> dict[str, Any]:
    resp = await client.get(f"{_base()}/documents/{doc_id}")
    return resp.json() if resp.status_code == 200 else {}


async def experiment_start_run(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    plan_id = str(args.get("plan_doc_id") or "")
    if not plan_id:
        return _failure(RuntimeError("plan_doc_id required"))
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            plan = await _doc(client, plan_id)
            body = {"type": "experiment-run", "title": f'Run: {plan.get("title", "Experiment")}', "format": "markdown",
                    "visibility": "internal", "created_by": AGENT_UID, "parent_id": plan_id,
                    "tags": ["experiment-run", "status:running"], "priority": "high"}
            if args.get("project_id"):
                body["project_id"] = args["project_id"]
            created = await client.post(f"{_base()}/documents", json=body)
            if created.status_code != 201 or not created.json().get("id"):
                return _failure(RuntimeError("Failed to create run document"))
            run_id = created.json()["id"]
            await client.post(f"{_base()}/documents/{run_id}/sections", json={
                "title": "Parameters", "content": json.dumps(args.get("parameters") or {}, ensure_ascii=False, indent=2),
                "content_type": "text", "section_type": "секция", "order": 1})
        await _announce("event.experiment_run_started", run_doc_id=run_id, plan_doc_id=plan_id)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return _reply({"run_doc_id": run_id, "plan_doc_id": plan_id})


async def experiment_record_result(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    run_id = str(args.get("run_doc_id") or "")
    success = bool(args.get("success", True))
    if not run_id:
        return _failure(RuntimeError("run_doc_id required"))
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            run = await _doc(client, run_id)
            if not run.get("id"):
                return _failure(RuntimeError(f"Run document {run_id} not found"))
            await client.post(f"{_base()}/documents/{run_id}/sections", json={
                "title": "Result", "content": str(args.get("result") or ""), "content_type": "text",
                "section_type": "секция", "order": len(run.get("sections", [])) + 1})
            await client.patch(f"{_base()}/documents/{run_id}/meta", json={"visibility": "project"})  # results become visible
            await client.post(f"{_base()}/documents/{run_id}/tags", json={"tag": "status:done" if success else "status:failed"})
        await _announce("event.experiment_result_recorded", run_doc_id=run_id, success=success)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return _reply({"run_doc_id": run_id, "success": success})


async def experiment_get_status(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    run_id = str(args.get("run_doc_id") or "")
    if not run_id:
        return _failure(RuntimeError("run_doc_id required"))
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            run = await _doc(client, run_id)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    status = next((t.replace("status:", "") for t in run.get("tags", []) if t.startswith("status:")), "unknown")
    return _reply({"run_doc_id": run_id, "status": status, "title": run.get("title", "")})


PLUGIN = None if not _base() or (os.environ.get("AGENT_ROLE") or "").strip() != "experiments" else Plugin(
    name="akinakes_experiment", description="Experiment runs as documents", always_loaded=True,
    tools=[
        _tool("experiment_start_run", "Starts a run of an experiment plan: creates the run document (a child of the plan, status running) with "
              "the parameters as its first section, and announces it on the bus.",
              {"plan_doc_id": {"type": "string"}, "parameters": {"type": "object"}, "project_id": {"type": "string"}},
              ["plan_doc_id"], experiment_start_run),
        _tool("experiment_record_result", "Adds the result to a run document, marks it done or failed, makes it visible to the project, "
              "and announces it on the bus.",
              {"run_doc_id": {"type": "string"}, "result": {"type": "string"}, "success": {"type": "boolean"}},
              ["run_doc_id"], experiment_record_result),
        _tool("experiment_get_status", "The status of a run (running, done, failed) and its title.",
              {"run_doc_id": {"type": "string"}}, ["run_doc_id"], experiment_get_status),
    ])
