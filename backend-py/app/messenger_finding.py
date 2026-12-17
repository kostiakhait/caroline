"""Facebook Messenger: search of messages and people, joining by invite link, leaving, reading a thread (2026-11-30).

Runs on the page of messenger.com through the helpers of messenger_channel.py. Words and selectors are in the tables
below (English and Russian interface). Not checked live yet."""

from __future__ import annotations

import re
from typing import Any

from app import messenger_channel as mc
from app.messenger_channel import MessengerError

_INVITE = re.compile(r"(?:https?://)?(?:www\.)?(?:m\.me/j/|messenger\.com/j/)([A-Za-z0-9_-]{6,})", re.IGNORECASE)
_THREAD = re.compile(r"messenger\.com/(?:t|e2ee/t)/(\d+)", re.IGNORECASE)

TXT = {"join": ["Join group", "Join chat", "Join", "Присоединиться", "Вступить в группу"]}
_JS_OPTIONS = """() => Array.from(document.querySelectorAll('[role="listbox"] [role="option"], [role="listbox"] a, [role="dialog"] [role="option"]'))
  .map(e => ({ text: (e.innerText || '').trim(), href: e.getAttribute('href') || '' })).filter(o => o.text)"""


def thread_id_of(target: str) -> str | None:
    if m := _THREAD.search(target or ""):
        return m.group(1)
    return target.strip() if re.fullmatch(r"\d{5,30}", (target or "").strip()) else None


async def _type_search(page: Any, query: str) -> None:
    box = page.locator(mc._SEL["search"]).first
    await box.click()
    await page.keyboard.press("Control+A")
    await page.keyboard.insert_text(query)
    await page.wait_for_timeout(2200)


async def _clear_search(page: Any) -> None:
    await page.keyboard.press("Control+A")
    await page.keyboard.press("Backspace")
    await page.keyboard.press("Escape")


async def search_messages(account: str, query: str, limit: int) -> list[dict[str, Any]]:
    """Threads the page's own search offers for the text: people and groups by name, and threads with a message that
    contains it (the page shows the thread and the snippet)."""
    async with mc._lock(account):
        page = await mc._ready_page(account)
        await _type_search(page, query)
        rows = await page.evaluate(mc._JS_CHAT_LIST, mc._SEL)
        await _clear_search(page)
    return [{"thread": r["id"], "name": r["name"], "text": r["last"]} for r in rows][:limit]


async def search_public(account: str, query: str, limit: int) -> list[dict[str, Any]]:
    """People on Messenger by name, also those the account has no thread with (the search's own suggestions). There is
    no directory of public groups or channels."""
    async with mc._lock(account):
        page = await mc._ready_page(account)
        await _type_search(page, query)
        options = await page.evaluate(_JS_OPTIONS)
        await _clear_search(page)
    out = []
    for o in options:
        m = re.search(r"/t/(\d+)", o["href"])
        out.append({"name": o["text"].split("\n")[0], "thread": m.group(1) if m else None, "text": " ".join(o["text"].split("\n")[1:])[:200]})
    return out[:limit]


async def join(account: str, target: str) -> str:
    m = _INVITE.search(target or "")
    if not m:
        raise MessengerError("target must be a group invite link (m.me/j/... or messenger.com/j/...): Messenger does not let a group be joined by name.")
    async with mc._lock(account):
        page = await mc._ready_page(account)
        await page.goto(f"{mc.MESSENGER_URL}j/{m.group(1)}", wait_until="domcontentloaded")
        await page.wait_for_timeout(3000)
        if not await page.evaluate(mc._JS_CLICK_TEXT, {"texts": TXT["join"]}):
            raise MessengerError("The Join button was not found: the link may be expired, or this account is already in the group.")
        await page.wait_for_timeout(2500)
    return "Asked Messenger to join the group."


async def leave(account: str, target: str) -> str:
    thread = thread_id_of(target)
    if thread is None:
        rows = await mc.list_chats(account)
        named = [r for r in rows if r["name"].strip().lower() == target.strip().lower()]
        if len(named) != 1:
            raise MessengerError(f'{len(named)} chats are named "{target}": give the thread id from messenger_list_chats.')
        thread = named[0]["id"]
    await mc.leave_group(account, thread)
    return f"Left the group {thread}."


async def read_post(account: str, target: str, with_comments: bool, limit: int) -> Any:
    """Messenger has no posts; the address of a thread gives the latest messages of that thread."""
    thread = thread_id_of(target)
    if thread is None:
        raise MessengerError("target must be a thread id (from messenger_list_chats) or a messenger.com/t/<id> link.")
    return await mc.read_thread_history(account, thread, max(1, min(limit, 200)))
