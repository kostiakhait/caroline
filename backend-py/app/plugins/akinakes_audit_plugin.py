"""The audit trail of a chain (AGENT_ROLE=audit, DOCUMENT_SERVICE_URL set): the id of the document where the events of that
chain were stored by app/akinakes_audit.py. Not loaded in any other role."""

from __future__ import annotations

import os
from typing import Any

import httpx

from app import akinakes_audit
from app.plugins.document_service_plugin import _base, _failure, _reply, _tool
from app.plugins.loader import Plugin


async def audit_trail(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    chain_id = str(args.get("chain_id") or "").strip()
    if not chain_id:
        return _failure(RuntimeError("chain_id is required."))
    try:
        async with httpx.AsyncClient(timeout=akinakes_audit.TIMEOUT_S) as client:
            doc_id = await akinakes_audit.trail_doc(client, chain_id, os.environ.get("AGENT_UID", ""), create=False)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return _reply({"chain_id": chain_id, "doc_id": doc_id, "note": "" if doc_id else "No event of this chain was recorded."})


PLUGIN = None if not _base() or (os.environ.get("AGENT_ROLE") or "").strip() != "audit" else Plugin(
    name="akinakes_audit", description="The audit trail of a chain", always_loaded=True,
    tools=[_tool("audit_trail", "The document with the recorded events of a chain (by its chainId); empty when none were recorded.",
                 {"chain_id": {"type": "string"}}, ["chain_id"], audit_trail)])
