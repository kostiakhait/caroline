"""Facebook and LinkedIn: search, join/follow, leave, read a post with its comments (2026-11-30).

Both run in Caroline's own browser through app/web_service_channel.py (goto_ready, click_text, lock_of). The search pages
and the words of the buttons are in the tables below (English and Russian interface); when a site changes its page,
only they change. Not checked live yet."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from app import web_service_channel as ws
from app.web_service_channel import ServiceError

SEARCH_PAGES = {
    "facebook": {"people": "https://www.facebook.com/search/people/?q={q}", "pages": "https://www.facebook.com/search/pages/?q={q}",
                 "groups": "https://www.facebook.com/search/groups/?q={q}", "posts": "https://www.facebook.com/search/posts/?q={q}"},
    "linkedin": {"people": "https://www.linkedin.com/search/results/people/?keywords={q}",
                 "companies": "https://www.linkedin.com/search/results/companies/?keywords={q}",
                 "groups": "https://www.linkedin.com/search/results/groups/?keywords={q}",
                 "posts": "https://www.linkedin.com/search/results/content/?keywords={q}"},
}
PUBLIC_KINDS = {"facebook": ("pages", "groups", "people"), "linkedin": ("companies", "groups", "people")}
HOSTS = {"facebook": ("facebook.com", "fb.com", "fb.me"), "linkedin": ("linkedin.com", "lnkd.in")}
TXT = {
    "join": ["Join group", "Join", "Request to join", "Вступить в группу", "Присоединиться", "Подать заявку"],
    "follow": ["Follow", "Подписаться", "Like", "Нравится"],
    "joined": ["Joined", "Вы в группе", "Участник", "Member"],
    "leave_group": ["Leave group", "Выйти из группы", "Leave"],
    "following": ["Following", "Вы подписаны", "Liked", "Вам нравится"],
    "unfollow": ["Unfollow", "Отписаться", "Unlike", "Не нравится"],
    "more_comments": ["View more comments", "View previous comments", "View all comments", "Show more comments", "Load more comments",
                      "Показать больше комментариев", "Показать предыдущие комментарии", "Посмотреть все комментарии"],
    "all_comments": ["All comments", "Все комментарии", "Most relevant", "Самые актуальные"],
}

_JS_RESULTS = """() => {
  const root = document.querySelector('[role="main"], main') || document.body;
  const out = [], seen = new Set();
  for (const a of root.querySelectorAll('a[href]')) {
    const text = (a.innerText || '').trim().replace(/\\s*\\n\\s*/g, ' · ');
    const href = a.href || '';
    if (text.length < 3 || text.length > 300 || seen.has(href)) continue;
    if (/\\/(search|hashtag|help|policy|settings)\\b/.test(href) && !/\\/groups\\//.test(href)) continue;
    seen.add(href);
    out.push({ text, url: href });
    if (out.length >= 60) break;
  }
  return out;
}"""

_JS_LINKS = """() => {
  const root = document.querySelector('[role="main"], main') || document.body;
  return Array.from(root.querySelectorAll('a[href]')).map(a => a.href).filter(Boolean);
}"""

_JS_TEXT = """() => { const m = document.querySelector('[role="main"], main') || document.body; return (m.innerText || '').slice(0, 40000); }"""


def check_url(service: str, target: str) -> str:
    """The address of `target`, which must be one of the service's own: a site is joined and read by its link."""
    text = (target or "").strip()
    host = urlparse(text if "//" in text else "https://" + text).netloc.lower().removeprefix("www.")
    if not text or not any(host == h or host.endswith("." + h) for h in HOSTS[service]):
        raise ServiceError(f"target must be a {HOSTS[service][0]} link (a page, group, company or post); search first with "
                           f"{service}_search(scope=\"public\") to get one.")
    return text if "//" in text else "https://" + text


def external_links(service: str, links: list[str]) -> list[str]:
    """Addresses that lead out of the site, with the site's own redirect wrapper (l.facebook.com/l.php?u=...) removed."""
    out: list[str] = []
    for link in links:
        parsed = urlparse(link)
        if parsed.netloc.endswith(("l.facebook.com", "lm.facebook.com")) or (parsed.netloc.endswith("linkedin.com") and parsed.path.startswith("/redir")):
            link = (parse_qs(parsed.query).get("u") or parse_qs(parsed.query).get("url") or [link])[0]
            parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        if parsed.scheme in ("http", "https") and host and not any(host == h or host.endswith("." + h) for h in HOSTS[service]) and link not in out:
            out.append(link)
    return out


async def _search_kinds(service: str, account: str, query: str, kinds: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    async with ws.lock_of(service, account):
        for kind in kinds:
            url = SEARCH_PAGES[service][kind].format(q=quote(query))
            page = await ws.ready_page(service, account)
            await page.goto(url, wait_until="domcontentloaded")
            try:
                await page.wait_for_selector('[role="main"], main', timeout=15000)
            except Exception:  # noqa: BLE001
                continue
            await page.wait_for_timeout(2200)
            rows += [{"kind": kind, **r} for r in await page.evaluate(_JS_RESULTS)]
    return rows[:limit]


def make_search_public(service: str):
    async def search_public(account: str, query: str, limit: int) -> list[dict[str, Any]]:
        return await _search_kinds(service, account, query, PUBLIC_KINDS[service], limit)
    return search_public


def make_search_messages(service: str):
    """What people posted that contains the text (the site's search of posts)."""
    async def search_messages(account: str, query: str, limit: int) -> list[dict[str, Any]]:
        return await _search_kinds(service, account, query, ("posts",), limit)
    return search_messages


def make_join(service: str):
    async def join(account: str, target: str) -> str:
        url = check_url(service, target)
        async with ws.lock_of(service, account):
            page = await ws.goto_ready(service, account, url, '[role="main"], main')
            await page.wait_for_timeout(1500)
            if await ws.click_text(page, TXT["join"]):
                await page.wait_for_timeout(2500)
                return "Asked to join the group (a group may need an admin's approval)."
            if await ws.click_text(page, TXT["follow"]):
                await page.wait_for_timeout(2000)
                return "Followed the page."
        raise ServiceError("Neither a Join nor a Follow button was found: this account is probably already in or following it, or the page does not allow it.")
    return join


def make_leave(service: str):
    async def leave(account: str, target: str) -> str:
        url = check_url(service, target)
        async with ws.lock_of(service, account):
            page = await ws.goto_ready(service, account, url, '[role="main"], main')
            await page.wait_for_timeout(1500)
            if await ws.click_text(page, TXT["joined"]):
                await page.wait_for_timeout(800)
                if await ws.click_text(page, TXT["leave_group"]):
                    await page.wait_for_timeout(800)
                    await ws.click_text(page, TXT["leave_group"], '[role="dialog"]')
                    await page.wait_for_timeout(1500)
                    return "Left the group."
            if await ws.click_text(page, TXT["following"]):
                await page.wait_for_timeout(800)
                if await ws.click_text(page, TXT["unfollow"]):
                    await page.wait_for_timeout(1500)
                    return "Unfollowed the page."
        raise ServiceError("The account does not appear to be a member of or following this page: no Joined/Following button was found.")
    return leave


def make_read_post(service: str):
    async def read_post(account: str, target: str, with_comments: bool, limit: int) -> Any:
        url = check_url(service, target)
        async with ws.lock_of(service, account):
            page = await ws.goto_ready(service, account, url, '[role="main"], main')
            await page.wait_for_timeout(1500)
            if with_comments:
                await ws.click_text(page, TXT["all_comments"])
                await page.wait_for_timeout(600)
                await ws.click_text(page, TXT["all_comments"], '[role="menu"], [role="listbox"]')
                for _ in range(12):
                    if not await ws.click_text(page, TXT["more_comments"]):
                        break
                    await page.wait_for_timeout(1500)
            text = await page.evaluate(_JS_TEXT)
            links = external_links(service, await page.evaluate(_JS_LINKS))
        return {"url": url, "text": text, "linksOutOfThePage": links[:80]}
    return read_post
