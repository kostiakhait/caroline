"""The akinakes audit trail, as a Caroline role (AGENT_AUDIT=1, DOCUMENT_SERVICE_URL set): every event on the Agent Bus that
carries a chainId is stored verbatim as a section of that chain's audit document in Document Service, as the old
AuditAgent did (agents/audit/audit_agent.py). Recording an event is code, not a turn of the model: events are many and
there is nothing to decide. Only the question "where is the trail of this chain" (query.audit_trail) is a turn."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

import httpx

from app.logging_setup import log_event

TIMEOUT_S = 30
TRAIL_TYPE = "audit-trail"
_chain_to_doc: dict[str, str] = {}
_is_trail: dict[str, bool] = {}  # doc_id -> it is an audit document


def _base() -> str:
    return (os.environ.get("DOCUMENT_SERVICE_URL") or "").strip().rstrip("/")


async def trail_doc(client: httpx.AsyncClient, chain_id: str, agent_uid: str, create: bool = True) -> str:
    """The audit document of this chain (found by its tags, created when there is none and create is true)."""
    if chain_id in _chain_to_doc:
        return _chain_to_doc[chain_id]
    resp = await client.get(f"{_base()}/documents", params={"tags": f"audit-trail,{chain_id}"})
    if resp.status_code == 200 and resp.json():
        _chain_to_doc[chain_id] = resp.json()[0]["id"]
        return _chain_to_doc[chain_id]
    if not create:
        return ""
    resp = await client.post(f"{_base()}/documents", json={
        "type": TRAIL_TYPE, "title": f"Audit — {chain_id[:16]}", "format": "json", "visibility": "internal",
        "created_by": agent_uid, "tags": ["audit-trail", chain_id], "priority": "low"})
    if resp.status_code == 201:
        _chain_to_doc[chain_id] = resp.json()["id"]
        return _chain_to_doc[chain_id]
    return ""


async def about_a_trail(client: httpx.AsyncClient, payload: dict[str, Any]) -> bool:
    """Whether the event is about an audit document. Recording one would write that document, which is another event
    about it, with a chain of its own and so a new document: without end (2026-12-15, live: 76 documents in minutes)."""
    doc_id = payload.get("doc_id") or payload.get("document_id") or ""
    if not doc_id:
        return False
    if doc_id not in _is_trail:
        resp = await client.get(f"{_base()}/documents/{doc_id}")
        if resp.status_code != 200:
            return False
        _is_trail[doc_id] = resp.json().get("type") == TRAIL_TYPE
    return _is_trail[doc_id]


async def record(msg: dict[str, Any], agent_uid: str, now: datetime | None = None) -> None:
    chain_id = (msg.get("envelope") or {}).get("chainId") or ""
    if not chain_id or not _base():
        return
    payload = msg.get("payload") or {}
    stamp = (now or datetime.now()).isoformat()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            if await about_a_trail(client, payload):
                return
            doc_id = await trail_doc(client, chain_id, agent_uid)
            if not doc_id:
                return
            await client.post(f"{_base()}/documents/{doc_id}/sections", json={
                "title": f'{stamp} — {payload.get("type") or "event.unknown"}',
                "content": json.dumps({"type": payload.get("type") or "event.unknown", "sender": (msg.get("envelope") or {}).get("senderUid") or "",
                                       "timestamp": stamp, "payload": payload}, ensure_ascii=False, indent=2),
                "content_type": "json_node", "section_type": "параграф", "order": 9999})
    except Exception as exc:  # noqa: BLE001 -- one event lost must not stop the trail of the others
        log_event("plugin:akinakes-audit", "record_failed", chain_id=chain_id, error=str(exc)[:200])
