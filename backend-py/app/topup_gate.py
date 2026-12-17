"""Caroline does not work on an empty piastre balance (owner, 2026-12-17), whichever engine a tab runs on (her own models,
the Claude or Codex subscription): every turn needs a positive balance of the person's SquirrelWisdom wallet.

A request of the person that finds the balance empty waits. In RoCat she tells the daemon (POST /topup/need), the browser
shows its top-up window, and the answer comes back (GET /topup/answer): "paid" -- the balance is read again and the
request goes on; "closed" -- the request is refused. Turns she makes herself (reminders, background work) are not started
on an empty balance at all. Without a host that can show the window, the request is refused at once.

The window asks the Caroline that called it for the balance and the payment page: GET /api/topup/balance,
POST /api/topup/checkout {provider, amountMinor} (routes at the end of this file).
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.logging_setup import log_event

router = APIRouter(prefix="/api/topup")

POSITIVE_TTL_S = 60.0       # a positive balance is believed this long between reads
_known: dict[str, Any] = {"balance": None, "at": 0.0}
WAITING_TEXT = "Waiting for a top-up of the piastre balance"
REFUSED_TEXT = "The request was refused: the piastre balance is empty"


def _host() -> tuple[str, str] | None:
    c, t = os.environ.get("CAROLINE_ROCAT_CONTROL"), os.environ.get("CAROLINE_ROCAT_CONTROL_TOKEN")
    return (c, t) if c and t else None


def product() -> str:
    return "ferret" if os.environ.get("CAROLINE_FERRET_EDITOR") == "1" else "caroline"


async def read_balance(fresh: bool = False) -> float | None:
    """The PIA balance, None when it cannot be read (not signed in, the server down): an unreadable balance does not stop her."""
    if not fresh and _known["balance"] is not None and _known["balance"] > 0 and time.monotonic() - _known["at"] < POSITIVE_TTL_S:
        return _known["balance"]
    from app.subscription_mode import get_sw_status, invalidate_sw_status

    invalidate_sw_status()
    try:
        st = await get_sw_status(serve_stale=False)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "topup_balance_read_failed", error=str(exc)[:200])
        return None
    if not st.logged_in or st.balance_pia is None:
        return None
    _known.update(balance=float(st.balance_pia), at=time.monotonic())
    return _known["balance"]


def known_positive() -> bool:
    """The turn needs no reading now: a positive balance read a moment ago, or no SquirrelWisdom account at all (nothing to
    read; she is not signed in, and that has its own handling)."""
    b = _known["balance"]
    if b is not None and b > 0 and time.monotonic() - _known["at"] < POSITIVE_TTL_S:
        return True
    try:
        from app.subscription_mode import load_credentials

        return not load_credentials()
    except Exception:  # noqa: BLE001
        return False


async def has_funds() -> bool:
    balance = await read_balance()
    return balance is None or balance > 0


async def _ask_host(request_id: str) -> str:
    """Shows the top-up window through RoCat and waits for the person: "paid" or "closed"."""
    host = _host()
    if host is None:
        return "closed"
    base, token = host
    headers = {"X-RoCat-Token": token}
    async with httpx.AsyncClient(timeout=40.0) as client:
        r = await client.post(f"http://{base}/topup/need", json={"id": request_id, "product": product()}, headers=headers)
        r.raise_for_status()
        while True:
            try:
                r = await client.get(f"http://{base}/topup/answer", params={"id": request_id, "wait": 25}, headers=headers)
                answer = (r.json() or {}).get("answer") or ""
            except Exception as exc:  # noqa: BLE001 -- the daemon restarting: asked again
                log_event("engine", "topup_answer_read_failed", error=str(exc)[:200])
                await asyncio.sleep(3)
                continue
            if answer:
                return answer


async def wait_for_topup() -> bool:
    """True when the person topped the balance up, False when the request is refused."""
    request_id = uuid.uuid4().hex
    log_event("engine", "topup_asked", id=request_id, product=product())
    try:
        answer = await _ask_host(request_id)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "topup_ask_failed", error=str(exc)[:200])
        answer = "closed"
    if answer == "paid":
        balance = await read_balance(fresh=True)
        ok = balance is None or balance > 0
        log_event("engine", "topup_answered", id=request_id, answer=answer, balance=balance, goes_on=ok)
        return ok
    log_event("engine", "topup_answered", id=request_id, answer=answer)
    return False


@router.get("/balance")
async def balance_route() -> Any:
    b = await read_balance(fresh=True)
    return {"pia": b}


@router.post("/checkout")
async def checkout_route(request: Request) -> Any:
    from app.subscription_mode import create_topup_checkout_url, invalidate_sw_status

    try:
        body = await request.json()
        url = await create_topup_checkout_url(str(body.get("provider") or "revolut"), int(body.get("amountMinor") or 1000))
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)[:300]}, status_code=502)
    invalidate_sw_status()
    return {"checkoutUrl": url}
