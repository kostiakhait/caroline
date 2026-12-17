"""Notifications of new mail for RoCat's tray, and the mail page's settings.

The page's refresh of the mailboxes notices what has come; RoCat's tray takes it (GET /mail/news) and shows it. A
letter is told once. The first look at a mailbox only records where it stands."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi import Request

from app import mail_reports
from app.logging_setup import log_event
from app.mail_api import _creds, _letter_id, _refresh_in_background, _server, _state, _who, router, FRESH_S
from app.plugins import email_plugin
from app.workspace_dir import WORKSPACE_DIR

DEFAULTS: dict[str, Any] = {"notify": "all", "quietFrom": "", "quietTo": "", "muted": [], "pictureSenders": [],
                            "undoSeconds": 8, "markRead": True, "signatureInReplies": True, "compact": False,
                            "below": False}
LOOK = 10
_pending: list[dict[str, Any]] = []


def _read(name: str) -> dict[str, Any]:
    try:
        data = json.loads((Path(WORKSPACE_DIR) / name).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(name: str, data: dict[str, Any]) -> None:
    (Path(WORKSPACE_DIR) / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def settings() -> dict[str, Any]:
    return {**DEFAULTS, **_read("mail-page-settings.json")}


def quiet(now: str, start: str, end: str) -> bool:
    """Whether HH:MM `now` falls into the quiet hours, which may cross midnight."""
    if not start or not end or start == end:
        return False
    return start <= now < end if start < end else now >= start or now < end


async def look(address: str, data: dict[str, Any], before: dict[str, Any] | None) -> None:
    """Called by the page's refresh with a mailbox's folders and counts."""
    seen = _read("mail-page-news.json")
    inbox = data.get("inbox") or "INBOX"
    counts = (data.get("counts") or {}).get(inbox)
    if address in seen and before and (before.get("counts") or {}).get(inbox) == counts:
        return
    creds = await _creds(address)
    page = await _server("email:listMessages", creds, folder=inbox, limit=LOOK, preview=True)
    letters = page.get("messages") or []
    names = [str(m.get("uid")) for m in letters]
    known = seen.get(address)
    seen = _read("mail-page-news.json")          # another mailbox may have written meanwhile
    seen[address] = [*names, *[u for u in known or [] if u not in names]][:200]
    _write("mail-page-news.json", seen)
    if known is None:
        return
    pop = email_plugin._is_pop3(creds)
    # an older letter that came into view because others were deleted is not news
    newest = max((int(u) for u in known if u.isdigit()), default=0)
    fresh = [m for m in letters if str(m.get("uid")) not in known and "\\Seen" not in (m.get("flags") or [])
             and (pop or int(m.get("uid") or 0) > newest)]
    if fresh:          # rules and spam act whatever the notifications are set to
        from app import mail_extra

        fresh = await mail_extra.sort_new(address, inbox, fresh, data)
    chosen = settings()
    if not fresh or chosen["notify"] == "off" or address in chosen["muted"] \
            or quiet(time.strftime("%H:%M"), chosen["quietFrom"], chosen["quietTo"]):
        return
    if chosen["notify"] == "important":
        try:
            await mail_reports.annotate(WORKSPACE_DIR, address, inbox, fresh)
        except Exception as exc:  # noqa: BLE001 -- what cannot be judged is told
            log_event("engine", "mail_news_judge_failed", error=str(exc)[:200])
        fresh = [m for m in fresh if m.get("important", True)]
    for m in reversed(fresh):
        _pending.append({"id": _letter_id(address, inbox, m.get("uid")), "from": _who(m.get("from")),
                         "subject": m.get("subject") or "", "preview": m.get("preview") or ""})


@router.get("/news")
async def news() -> Any:
    """What has come since the last time this was asked."""
    if not _state["at"] or time.monotonic() - _state["at"] > FRESH_S:
        _refresh_in_background()
    from app import mail_extra

    _pending.extend(mail_extra.woken())
    taken = _pending[:]
    del _pending[:len(taken)]
    return {"news": taken}


@router.get("/settings")
async def get_settings() -> Any:
    return settings()


@router.post("/settings")
async def set_settings(request: Request) -> Any:
    body = await request.json()
    values = settings()
    values.update({k: body[k] for k in DEFAULTS if k in body and isinstance(body[k], type(DEFAULTS[k]))})
    _write("mail-page-settings.json", values)
    return values
