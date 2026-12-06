"""One set of discovery tools for every messenger (2026-11-30).

The tools of each messenger used to reach only chats the account already had, so a channel it was not in, a post with
links in its comments, or a message in a chat nobody remembered could not be found, and "not found" was said anyway.
Now every service answers the same five questions under the same names:

    <service>_search(query, scope)         scope my_chats | messages | public
    <service>_join(target)                 a name, a link or an invite
    <service>_leave(target)
    <service>_read_post(target, with_comments)

A service that does not allow one of them still has the tool, and it says so in words -- never an empty result that
reads as "not found". `messengers_search` (messengers_search_plugin.py) asks every connected account of every service
at once. This module holds only what is the same everywhere; each service gives its own `Capabilities`."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.context_cap import cap_count
from app.plugins.loader import PluginTool

SCOPES = ("my_chats", "messages", "public")
SCOPE_WORDS = {
    "my_chats": "the chats this account already has",
    "messages": "the text of messages in the account's chats",
    "public": "people, channels and groups outside the account's chats",
}


@dataclass
class Capabilities:
    """What one service can do. A missing function means the service does not allow it; `refusals` says why, per
    capability name ("public", "messages", "join", "leave", "read_post", "comments")."""

    label: str                                                        # "Telegram"
    accounts: Callable[[], list[str]]                                 # connected accounts
    find_my_chats: Callable[[str, str, int], Awaitable[Any]] | None = None     # (account, query, limit)
    search_messages: Callable[[str, str, int], Awaitable[Any]] | None = None
    search_public: Callable[[str, str, int], Awaitable[Any]] | None = None
    join: Callable[[str, str], Awaitable[str]] | None = None                   # (account, target) -> what happened
    leave: Callable[[str, str], Awaitable[str]] | None = None
    read_post: Callable[[str, str, bool, int], Awaitable[Any]] | None = None   # (account, target, with_comments, limit)
    errors: tuple[type[Exception], ...] = ()                          # the service's own readable errors
    refusals: dict[str, str] = field(default_factory=dict)
    valid_account: Callable[[str], bool] = lambda account: account in ("self", "owner")
    default_account: str = "self"


REGISTRY: dict[str, Capabilities] = {}


def register(service: str, caps: Capabilities) -> None:
    REGISTRY[service] = caps


def refusal(caps: Capabilities, what: str, default: str) -> str:
    return f"{caps.label} does not allow this: {caps.refusals.get(what, default)}"


def _scope_handler(caps: Capabilities, scope: str) -> Callable[[str, str, int], Awaitable[Any]] | None:
    return {"my_chats": caps.find_my_chats, "messages": caps.search_messages, "public": caps.search_public}[scope]


async def search_one(service: str, account: str, query: str, scope: str, limit: int = 20) -> dict[str, Any]:
    """{"ok": bool, "text" | "rows"}: one service's answer for one account, never raising."""
    caps = REGISTRY[service]
    handler = _scope_handler(caps, scope)
    if handler is None:
        return {"ok": False, "text": refusal(caps, scope, f"it cannot search {SCOPE_WORDS[scope]}.")}
    try:
        rows = await handler(account, query, limit)
    except caps.errors as exc:
        return {"ok": False, "text": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "text": f"{caps.label} search failed: {exc}"}
    return {"ok": True, "rows": rows}


def _account_or_error(caps: Capabilities, args: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    account = str(args.get("account") or caps.default_account).strip()
    if not caps.valid_account(account):
        return account, {"text": f'"account" {account!r} is not one of this service\'s accounts.', "is_error": True}
    return account, None


def make_tools(service: str, caps: Capabilities) -> list[PluginTool]:
    """The four tools of `service`, named <service>_search/_join/_leave/_read_post, registered for the fan-out."""
    register(service, caps)

    async def search(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
        account, error = _account_or_error(caps, args)
        if error:
            return error
        query = str(args.get("query") or "").strip()
        if not query:
            return {"text": f'{service}_search needs "query".', "is_error": True}
        scope = str(args.get("scope") or "my_chats").strip()
        if scope not in SCOPES:
            return {"text": f'scope must be one of {", ".join(SCOPES)}.', "is_error": True}
        result = await search_one(service, account, query, scope, int(args.get("limit") or 20))
        if not result["ok"]:
            return {"text": result["text"], "is_error": True}
        rows = result["rows"]
        looked = SCOPE_WORDS[scope]
        if not rows:
            return {"text": f"{caps.label} (account {account}) found nothing for {query!r} in {looked}."
                            + ("" if scope == "public" else ' That is not everywhere: scope "public" looks beyond the account\'s chats.')}
        if isinstance(rows, list):
            rows, _cut = cap_count(rows)
        return {"text": f"{caps.label} (account {account}), {looked}, for {query!r}:\n{rows}"}

    async def act(args: dict[str, Any], what: str, call: Callable[..., Awaitable[str]] | None) -> dict[str, Any]:
        account, error = _account_or_error(caps, args)
        if error:
            return error
        target = str(args.get("target") or "").strip()
        if not target:
            return {"text": f'{service}_{what} needs "target".', "is_error": True}
        if call is None:
            return {"text": refusal(caps, what, f"it has no way to {what} a chat from here."), "is_error": True}
        try:
            return {"text": f'{await call(account, target)} (account="{account}")'}
        except caps.errors as exc:
            return {"text": str(exc), "is_error": True}
        except Exception as exc:  # noqa: BLE001
            return {"text": f"{caps.label} could not {what}: {exc}", "is_error": True}

    async def join(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
        return await act(args, "join", caps.join)

    async def leave(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
        return await act(args, "leave", caps.leave)

    async def read_post(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
        account, error = _account_or_error(caps, args)
        if error:
            return error
        target = str(args.get("target") or "").strip()
        if not target:
            return {"text": f'{service}_read_post needs "target".', "is_error": True}
        if caps.read_post is None:
            return {"text": refusal(caps, "read_post", "it has no way to read a post by its address."), "is_error": True}
        with_comments = bool(args.get("with_comments", True))
        note = ""
        if with_comments and "comments" in caps.refusals:
            note = f"\n(Comments: {caps.refusals['comments']})"
        try:
            post = await caps.read_post(account, target, with_comments, int(args.get("limit") or 50))
        except caps.errors as exc:
            return {"text": str(exc), "is_error": True}
        except Exception as exc:  # noqa: BLE001
            return {"text": f"{caps.label} could not give the post: {exc}", "is_error": True}
        return {"text": f"{post}{note}"}

    who = '`account`: "self" (default) or "owner"; the owner\'s account only when the owner asked for it.'
    return [
        PluginTool(
            f"{service}_search",
            f"Searches {caps.label}. `scope`: \"my_chats\" (default: chats the account already has), \"messages\" (text of "
            "messages in them), \"public\" (people, channels and groups the account is NOT in). Never conclude "
            "something does not exist from my_chats alone; a scope the service does not allow says so. " + who,
            {"query": str, "scope": str | None, "limit": int | None, "account": str | None}, search,
        ),
        PluginTool(
            f"{service}_join",
            f"Joins or follows a channel, group or page on {caps.label}: `target` is its name, link or invite. From the "
            "owner's account only when the owner asked; from your own account it is your call. " + who,
            {"target": str, "account": str | None}, join,
        ),
        PluginTool(
            f"{service}_leave",
            f"Leaves or unfollows a channel, group or page on {caps.label} by name or link. " + who,
            {"target": str, "account": str | None}, leave,
        ),
        PluginTool(
            f"{service}_read_post",
            f"Reads one post by its link on {caps.label} and, with `with_comments` (default true), the comments under "
            "it -- where people leave links and replies. `limit` caps the comments (default 50). " + who,
            {"target": str, "with_comments": bool | None, "limit": int | None, "account": str | None}, read_post,
        ),
    ]


async def fan_out(query: str, scope: str, limit: int = 10, services: list[str] | None = None) -> list[dict[str, Any]]:
    """The same search in every connected account of every (or the named) service at once."""
    jobs: list[tuple[str, str]] = []
    for service, caps in REGISTRY.items():
        if services and service not in services:
            continue
        try:
            jobs += [(service, account) for account in caps.accounts()]
        except Exception:  # noqa: BLE001
            continue
    results = await asyncio.gather(*(search_one(s, a, query, scope, limit) for s, a in jobs))
    return [{"service": s, "account": a, **r} for (s, a), r in zip(jobs, results)]
