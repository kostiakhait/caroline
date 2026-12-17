"""WhatsApp: search of messages and channels, joining by invite or channel link, leaving, reading a channel (2026-11-30).

Everything runs on the page of web.whatsapp.com, through the helpers of whatsapp_channel.py. Words of the page's buttons
and the selectors are in the tables below (English and Russian interface): when WhatsApp changes its page, only they
change. Not checked live yet."""

from __future__ import annotations

import re
from typing import Any

from app import whatsapp_channel as wa
from app.whatsapp_channel import WhatsAppError

_INVITE = re.compile(r"(?:https?://)?chat\.whatsapp\.com/([A-Za-z0-9]{16,})", re.IGNORECASE)
_CHANNEL = re.compile(r"(?:https?://)?(?:www\.)?whatsapp\.com/channel/([A-Za-z0-9_-]{10,})", re.IGNORECASE)

SEL = {
    "channels_tab": 'button[aria-label="Channels" i], [data-icon="newsletter-outline"], [data-icon="channels"], button[aria-label="Каналы" i]',
    "find_channels": '[contenteditable="true"][role="textbox"], input[type="text"], input[type="search"]',
}
TXT = {
    "join_group": ["Join group", "Join chat", "Вступить в группу", "Присоединиться к группе"],
    "follow": ["Follow", "Подписаться"],
    "unfollow": ["Unfollow", "Отписаться"],
    "find_channels": ["Find channels", "Найти каналы"],
    "menu": ["Menu", "Меню"],
}


def parse_link(target: str) -> tuple[str, str] | None:
    """("invite", code) for a group invite link, ("channel", code) for a channel link, else None."""
    if m := _INVITE.search(target or ""):
        return "invite", m.group(1)
    if m := _CHANNEL.search(target or ""):
        return "channel", m.group(1)
    return None


async def _click_any(page: Any, texts: list[str]) -> bool:
    return bool(await page.evaluate(wa._JS_CLICK_TEXT, {"texts": texts}))


async def search_messages(account: str, query: str, limit: int) -> list[dict[str, Any]]:
    """What the page's own search shows for the text: chats whose name matches and messages that contain it, with the
    chat they are in. The page lists them together; `text` is the snippet it shows."""
    async with wa._lock(account):
        page = await wa._ready_page(account)
        box = page.locator(wa._SEL["search"]).first
        await box.click()
        await page.keyboard.press("Control+A")
        await page.keyboard.insert_text(query)
        await page.wait_for_timeout(2500)
        rows = await page.evaluate(wa._JS_CHAT_LIST, wa._SEL)
        await page.keyboard.press("Escape")
    return [{"chat": r["title"], "text": r["last"]} for r in rows][:limit]


async def search_public(account: str, query: str, limit: int) -> list[dict[str, Any]]:
    """WhatsApp has a directory of channels only; people and groups cannot be searched outside one's own chats."""
    async with wa._lock(account):
        page = await wa._ready_page(account)
        tab = page.locator(SEL["channels_tab"]).first
        if not await tab.count():
            raise WhatsAppError("The Channels tab was not found on the page.")
        await tab.click()
        await page.wait_for_timeout(1200)
        await _click_any(page, TXT["find_channels"])
        await page.wait_for_timeout(1200)
        box = page.locator(SEL["find_channels"]).last
        await box.click()
        await page.keyboard.insert_text(query)
        await page.wait_for_timeout(2500)
        rows = await page.evaluate(wa._JS_CHAT_LIST, wa._SEL)
        titles = await page.evaluate(
            "() => Array.from(document.querySelectorAll('[role=\"listitem\"], [role=\"row\"]')).map(e => (e.innerText || '').trim()).filter(Boolean)")
    seen = {r["title"] for r in rows}
    out = [{"channel": r["title"], "text": r["last"]} for r in rows]
    out += [{"channel": t.split("\n")[0], "text": " ".join(t.split("\n")[1:])[:300]} for t in titles if t.split("\n")[0] not in seen]
    return out[:limit]


async def join(account: str, target: str) -> str:
    link = parse_link(target)
    if link is None:
        raise WhatsAppError("target must be a group invite link (chat.whatsapp.com/...) or a channel link (whatsapp.com/channel/...); "
                            "WhatsApp does not let a group or person be joined by name.")
    kind, code = link
    async with wa._lock(account):
        page = await wa._ready_page(account)
        if kind == "invite":
            await page.goto(f"{wa.WHATSAPP_URL}accept?code={code}", wait_until="domcontentloaded")
            await page.wait_for_timeout(3000)
            if not await _click_any(page, TXT["join_group"]):
                raise WhatsAppError("The Join group button was not found: the invite may be revoked, or this account is already in the group.")
            await page.wait_for_timeout(2500)
            return "Asked WhatsApp to join the group (it may need an admin's approval)."
        await page.goto(f"{wa.WHATSAPP_URL}channel/{code}", wait_until="domcontentloaded")
        await page.wait_for_timeout(3000)
        if not await _click_any(page, TXT["follow"]):
            raise WhatsAppError("The Follow button was not found: the channel may not exist, or it is already followed.")
        await page.wait_for_timeout(1500)
        return "Followed the channel."


async def leave(account: str, target: str) -> str:
    """A group by its id or name (leave_group); a channel by its link (unfollow)."""
    link = parse_link(target)
    if link is None or link[0] == "invite":
        if link is not None:
            raise WhatsAppError("an invite link does not name a group this account is in; give the group's id or name from whatsapp_list_chats.")
        chat = target if "@" in target else wa._chat_list_id(account, target)
        await wa.leave_group(account, chat)
        return "Left the group."
    async with wa._lock(account):
        page = await wa._ready_page(account)
        await page.goto(f"{wa.WHATSAPP_URL}channel/{link[1]}", wait_until="domcontentloaded")
        await page.wait_for_timeout(3000)
        if not await _click_any(page, TXT["unfollow"]):
            raise WhatsAppError("The Unfollow button was not found: the channel is probably not followed.")
        await page.wait_for_timeout(800)
        await _click_any(page, TXT["unfollow"])
        await page.wait_for_timeout(1000)
    return "Unfollowed the channel."


async def read_post(account: str, target: str, with_comments: bool, limit: int) -> Any:
    """The latest messages of a channel (or of a group, by its id or name). Channels have no comments."""
    link = parse_link(target)
    async with wa._lock(account):
        page = await wa._ready_page(account)
        if link is not None and link[0] == "channel":
            await page.goto(f"{wa.WHATSAPP_URL}channel/{link[1]}", wait_until="domcontentloaded")
            await page.wait_for_timeout(3500)
            title = await page.evaluate(wa._JS_HEADER, wa._SEL)
        elif link is None:
            chat = target if "@" in target else wa._chat_list_id(account, target)
            title = {"title": await wa._open_chat(account, page, chat)}
        else:
            raise WhatsAppError("an invite link cannot be read before joining; use whatsapp_join first.")
        messages = await wa._read_messages(page)
    shown = [{"id": m.get("id"), "from": m.get("senderName") or m.get("sender"), "time": m.get("time"), "text": m.get("text")}
             for m in messages[-max(1, min(limit, 200)):]]
    return {"channel": (title or {}).get("title"), "messages": shown}
