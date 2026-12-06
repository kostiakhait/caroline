"""messengers_search -- one search in every messenger at once (2026-11-30).

Asks every connected account of every messenger (Telegram, WhatsApp, Messenger, Facebook, LinkedIn, Slack, Discord,
Signal, Ratatosk) the same question, and returns what each answered, tagged by service and account. A service that
cannot answer that kind of search says so in its own row: nothing is left out silently."""

from __future__ import annotations

from typing import Any

from app.plugins import messenger_discovery as discovery
from app.plugins.loader import Plugin, PluginTool


async def messengers_search(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"text": 'messengers_search needs "query".', "is_error": True}
    scope = str(args.get("scope") or "public").strip()
    if scope not in discovery.SCOPES:
        return {"text": f'scope must be one of {", ".join(discovery.SCOPES)}.', "is_error": True}
    services = [s.strip().lower() for s in str(args.get("services") or "").split(",") if s.strip()] or None
    answers = await discovery.fan_out(query, scope, int(args.get("limit") or 10), services)
    if not answers:
        return {"text": "No messenger account is connected, so nothing was searched.", "is_error": True}
    lines = [f"Search for {query!r}, scope {scope!r}, in {len(answers)} account(s):"]
    for a in answers:
        head = f'- {a["service"]} / {a["account"]}: '
        if not a["ok"]:
            lines.append(head + a["text"])
        elif not a["rows"]:
            lines.append(head + "searched, nothing found")
        else:
            lines.append(head + str(a["rows"]))
    return {"text": "\n".join(lines)}


PLUGIN = Plugin(
    name="messengers_search",
    usage_instructions=(
        "messengers_search(query, scope) runs one search in every connected messenger account at once; use it when you "
        "do not know where a person, channel, group or message is. `scope`: \"public\" (default: people, channels and "
        "groups outside the accounts' chats), \"messages\" (message text) or \"my_chats\". Each row names the service "
        "and says what that service found or why it cannot search that way. Then use that service's own tools "
        "(<service>_join, <service>_read_post ...) on a hit. \"Not found\" only after the services that can search "
        "this way did."
    ),
    tools=[
        PluginTool(
            "messengers_search",
            "One search in every connected messenger account (Telegram, WhatsApp, Messenger, Facebook, LinkedIn, Slack, "
            "Discord, Signal, Ratatosk) at once. `scope`: \"public\" (default), \"messages\" or \"my_chats\"; "
            "`services`: optional comma-separated names to limit it.",
            {"query": str, "scope": str | None, "services": str | None, "limit": int | None}, messengers_search,
        ),
    ],
    always_loaded=True,
)
