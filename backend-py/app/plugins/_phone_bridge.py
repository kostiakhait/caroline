"""Caroline on a phone (RoCat for Android, rocat docs/PLAN-ANDROID.md 6.5): RoCat takes over the Caroline companion app.

The phone's SMS, contacts and SIM cards are served by RoCat's loopback bridge (RocatPhoneBridge.java), whose address and
token rocatd passes on to her (CAROLINE_PHONE_BRIDGE, CAROLINE_PHONE_BRIDGE_TOKEN). Two uses:

- her own companion tools reach this phone's SMS and contacts here, at once, without the server: companion_api treats
  this phone (local_device_id) as a device like any paired one, and answers for it through the bridge;
- this phone answers the companion_* commands of the person's computer as the companion app did (CompanionOpsService.kt):
  the same devices/<deviceId>/ paths, rows and two-phase accept/result, so the desktop Caroline does not change. The
  phone's device id is its own, kept in her workspace.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from pathlib import Path
from typing import Any

import aiohttp

from app.logging_setup import log_event
from app.phone import ON_PHONE

POLL_INTERVAL_S = 5.0  # CompanionOpsService.POLL_INTERVAL_MS
HEARTBEAT_INTERVAL_S = 60.0  # CompanionOpsService.HEARTBEAT_INTERVAL_MS
BRIDGE_TIMEOUT_S = 60.0  # a send waits up to 20 s for the radio, a first dump reads two thousand rows


class PhonePermissionError(Exception):
    """The person has not given RoCat the permission this needs; a notification on the phone asks for it."""


def enabled() -> bool:
    return ON_PHONE and bool(os.environ.get("CAROLINE_PHONE_BRIDGE")) and bool(os.environ.get("CAROLINE_PHONE_BRIDGE_TOKEN"))


async def call(path: str, payload: dict[str, Any] | None = None) -> Any:
    """One operation of the bridge (POST JSON, JSON back)."""
    if not enabled():
        raise RuntimeError("this is not RoCat on a phone: there is no phone bridge")
    url = os.environ["CAROLINE_PHONE_BRIDGE"].rstrip("/") + path
    headers = {"x-rocat-token": os.environ["CAROLINE_PHONE_BRIDGE_TOKEN"]}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=BRIDGE_TIMEOUT_S)) as http:
        async with http.post(url, json=payload or {}, headers=headers) as resp:
            body = await resp.json(content_type=None)
            if resp.status == 403:
                raise PhonePermissionError(str((body or {}).get("message") or "RoCat has no permission for this on the phone"))
            if resp.status != 200:
                raise RuntimeError(f"phone bridge {path}: {resp.status} {(body or {}).get('error')}")
            return body


# --- this phone as a device -----------------------------------------------------------------------------------------

_device_id: str | None = None


def local_device_id(workspace_dir: str) -> str | None:
    """This phone's device id (a random one, kept in her workspace, as the companion kept its own); None off a phone."""
    global _device_id
    if not enabled():
        return None
    if _device_id is None:
        path = Path(workspace_dir) / "phone-device-id.txt"
        try:
            _device_id = path.read_text(encoding="utf-8").strip() or None
        except OSError:
            _device_id = None
        if _device_id is None:
            _device_id = uuid.uuid4().hex
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_device_id + "\n", encoding="utf-8")
    return _device_id


def is_local(workspace_dir: str, device_id: str) -> bool:
    return enabled() and device_id == local_device_id(workspace_dir)


async def info() -> dict[str, Any]:
    """{phoneNumber, model, sims}: what the heartbeat says of this phone."""
    answer = await call("/info")
    sims = answer.get("sims") or []
    number = next((s.get("number") for s in sims if s.get("defaultSms") and s.get("number")), None)
    number = number or next((s.get("number") for s in sims if s.get("number")), None)
    return {"phoneNumber": number, "model": answer.get("model"), "sims": sims}


async def operation(family: str, op: str | None, payload: dict[str, Any]) -> Any:
    """A request of a family (contacts, sms_query, logs) answered here, with the rows the companion app answered."""
    if family == "contacts":
        if op == "list":
            return await call("/contacts/list")
        if op == "search":
            return await call("/contacts/search", {"query": str(payload.get("query") or "")})
        if op == "create":
            return await call("/contacts/create", {"name": payload.get("name"), "numbers": payload.get("numbers")})
        return {"error": f"unknown contacts op '{op}'"}
    if family == "sms_query":
        if op == "search":
            return await call("/sms/search", {"query": payload.get("query"), "address": payload.get("address"),
                                              "limit": payload.get("limit") or 50})
        return {"error": f"unknown sms_query op '{op}'"}
    if family == "logs":
        if op == "tail":
            answer = await call("/logs", {"maxChars": payload.get("maxChars") or 20000})
            text = str(answer.get("log") or "")
            return {"ok": True, "log": text, "truncated": len(text) >= int(payload.get("maxChars") or 20000)}
        return {"error": f"unknown logs op '{op}'"}
    return {"error": f"unknown family {family}"}


async def send_sms(to: str, text: str, sub_id: int | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"to": to, "text": text}
    if sub_id is not None:
        payload["subId"] = sub_id
    try:
        return await call("/sms/send", payload)
    except PhonePermissionError as exc:
        return {"ok": False, "error": str(exc)}


async def dump_sms(since: int | None) -> list[dict[str, Any]]:
    answer = await call("/sms/dump", {"since": since})
    return list(answer.get("messages") or [])


# --- answering the person's computer (CompanionOpsService.kt) ------------------------------------------------------


def _pending(entries: dict[str, Any], answered: set[str], now_ms: float) -> list[tuple[str, dict[str, Any]]]:
    """RequestQueue.pendingRequests: not answered yet, not expired; the newest first."""
    out = []
    for op_id, payload in entries.items():
        if not isinstance(payload, dict) or op_id in answered:
            continue
        expires = payload.get("expiresAt")
        if isinstance(expires, (int, float)) and expires < now_ms:
            continue
        out.append((op_id, payload))
    out.reverse()
    return out


class _Responder:
    def __init__(self, workspace_dir: str) -> None:
        self.workspace_dir = workspace_dir
        self.answered: set[str] = set()
        self.heartbeat_at = 0.0

    @property
    def base(self) -> str:
        return f"devices/{local_device_id(self.workspace_dir)}"

    async def heartbeat(self) -> None:
        from app.plugins import companion_api as api

        now = time.time()
        if now - self.heartbeat_at < HEARTBEAT_INTERVAL_S:
            return
        me = await info()
        # "app": RoCat; while the companion app is still on the same phone, RoCat is the one that answers (list_devices)
        await api.set_mine(f"{self.base}/info", {**me, "lastSeenAt": int(now * 1000), "app": "rocat"})
        self.heartbeat_at = now

    async def outbox(self) -> None:
        from app.plugins import companion_api as api

        base = f"{self.base}/sms/outbox"
        entries = await api.get_all_mine(base)
        for op_id, payload in entries.items():
            if not isinstance(payload, dict):
                continue
            result_path = f"{self.base}/sms/outbox_result/{op_id}"
            if await api.get_mine(result_path) is not None:
                continue  # done, the computer has not cleaned up yet
            if payload.get("status") != "accepted":
                await api.set_mine(f"{base}/{op_id}", {**payload, "status": "accepted"})
            sub_id = payload.get("subId")
            # shielded: a stop between the send and its recorded result would send it twice
            result = await asyncio.shield(self._send_and_record(result_path, str(payload.get("to") or ""),
                                                                str(payload.get("text") or ""),
                                                                int(sub_id) if isinstance(sub_id, (int, float)) else None))
            log_event("plugin:companion", "phone_outbox_sent", op_id=op_id, ok=bool(result.get("ok")))

    async def _send_and_record(self, result_path: str, to: str, text: str, sub_id: int | None) -> dict[str, Any]:
        from app.plugins import companion_api as api

        result = await send_sms(to, text, sub_id)
        await api.set_mine(result_path, {"ok": True} if result.get("ok") else {"ok": False, "error": result.get("error")})
        return result

    async def sms_sync(self) -> None:
        from app.plugins import companion_api as api

        base = f"{self.base}/sms"
        request = await api.get_mine(f"{base}/sync_request")
        if not isinstance(request, dict):
            return
        if await api.get_mine(f"{base}/sync_response") is not None:
            return
        since = request.get("since")
        messages = await dump_sms(int(since) if isinstance(since, (int, float)) else None)
        await api.set_mine(f"{base}/sync_response", {"messages": messages})

    async def requests(self, family: str) -> None:
        from app.plugins import companion_api as api

        base = f"{self.base}/{family}"
        entries = await api.get_all_mine(f"{base}/requests")
        for op_id, payload in _pending(entries, self.answered, time.time() * 1000):
            response_path = f"{base}/responses/{op_id}"
            if await api.get_mine(response_path) is not None:
                self.answered.add(op_id)
                continue
            if payload.get("status") != "accepted":
                await api.set_mine(f"{base}/requests/{op_id}", {**payload, "status": "accepted"})
            try:
                result = await operation(family, payload.get("op"), payload)
            except Exception as exc:  # noqa: BLE001 -- the computer gets the error as the companion gave it
                result = {"error": str(exc)}
            await api.set_mine(response_path, result)
            self.answered.add(op_id)


async def _loop(name: str, work: Any) -> None:
    while True:
        try:
            from app.login_api import is_logged_in

            if is_logged_in():
                await work()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- a bad tick never ends the loop
            log_event("plugin:companion", "phone_responder_tick_failed", loop=name, error=str(exc)[:300])
        await asyncio.sleep(POLL_INTERVAL_S)


def start_phone_responder(workspace_dir: str) -> list[asyncio.Task[None]]:
    """Started once at her start on a phone: three loops, as the companion's (presence and texts never wait behind a long
    queue of lookups)."""
    if not enabled():
        return []
    from app.task_supervisor import supervise

    r = _Responder(workspace_dir)
    log_event("plugin:companion", "phone_responder_starting", device_id=local_device_id(workspace_dir))

    async def presence() -> None:
        await _loop("presence", r.heartbeat)

    async def texts() -> None:
        async def tick() -> None:
            await r.outbox()
            await r.sms_sync()
        await _loop("sms", tick)

    async def lookups() -> None:
        async def tick() -> None:
            for family in ("contacts", "sms_query", "logs"):
                await r.requests(family)
        await _loop("requests", tick)

    return [supervise("phone_presence", presence), supervise("phone_texts", texts), supervise("phone_lookups", lookups)]
