"""The memory advisor (2026-10-26, explicit instruction after a reinstalled Caroline did not know her owner and
did not look in her memory: "there must be an advisor microagent that demands the search in memory when the
request implies it" -- one general mechanism, no special cases).

For every real user message, before an engine sees it, the sw.memory.need microagent decides whether the
answer may depend on something Caroline already knows. If so, the CODE runs the memory search (request_info's
own query path) and the result goes to the engine as a block glued to the message -- so the weakest model of
the SW cascade, Claude and Codex all get the same help, and none of them has to remember to look.

A hint, not a restriction (like the tool advisor): the block says what was searched and found. Fail-open:
any failure is logged and the message goes on unchanged -- except that an advisor that cannot decide counts
as "memory is needed" (a needless look-up costs little, a missed one makes her answer as if she did not know
the user)."""

from __future__ import annotations

import asyncio
import time

from app.logging_setup import log_event

# The whole advisor must never hold a message for long.
TOTAL_TIMEOUT_S = 25.0
SEARCH_TIMEOUT_S = 20.0
# A search hands over what it has by then and goes on; it must be well inside SEARCH_TIMEOUT_S, or everything found
# is thrown away with the cancelled call (2026-11-30: the tool's own 30 s lay beyond the advisor's 20 s).
SEARCH_SOFT_S = 12.0
KEPT_MAX_CHARS = 6000

# What was found after a message had gone on: it goes with the next message of that tab, it does not open a turn.
_kept: dict[str, list[str]] = {}
_retries: set[asyncio.Task] = set()


def keep_for_next(tab_id: str | None, text: str) -> None:
    _kept.setdefault(tab_id or "1", []).append(text)


def take_kept(tab_id: str | None) -> str:
    texts = _kept.pop(tab_id or "1", [])
    if not texts:
        return ""
    return ("[Found by memory after your earlier reply. Use it if it bears on what the user says now; do not answer it "
            "by itself.]\n" + "\n".join(texts)[-KEPT_MAX_CHARS:])
MAX_BLOCK_CHARS = 6000

BLOCK_HEADER = "[Memory look-up done for this message"


# What a message that is not an order to act on must NOT turn into (2026-11-17, explicit instruction: Caroline "works
# badly when she is not asked to do anything right now -- only to answer or to remember": she wrote drafts to people,
# started agents and took up old items). One block per message, glued by the code, so no engine has to remember it.
KIND_BLOCKS = {
    "answer": "the user asks only a question. Answer it in words.",
    "remember": "the user tells you something to keep (a fact, a preference, a rule, a correction). Save it with save_info "
                "and confirm in one short line.",
    "discuss": "the user is thinking aloud or working something out with you. Talk it through; make no move yet.",
}
KIND_RULES = (" Do exactly that and nothing else: do not send or write to anyone, do not prepare or show a draft nobody asked "
              "for, do not start agents or other work, and do not take up earlier open items, reports or reminders as if "
              "they were this request. If you notice something else that may need doing, say so in one line and wait for "
              "the user's word. If the user's next message is a command, then act.]")


def kind_block(kind: str) -> str:
    text = KIND_BLOCKS.get(kind)
    return f"[Request kind: {text}{KIND_RULES}" if text else ""


async def _decide(message: str, dialogue: list[str], tab_id: str | None) -> tuple[bool, list[str], str, str]:
    """(memory needed, queries, why, request kind). The advisor failing means: needed, the message itself as the query,
    kind "do" (no restriction is added when the kind is unknown)."""
    from app.microagents.sw_memory_need import MEMORY_NEED
    from app.plugins.voice_api import _run_local_microagent

    try:
        result = await _run_local_microagent(MEMORY_NEED, "app.microagents.sw_memory_need", {"message": message, "dialogue": dialogue})
    except Exception as exc:  # noqa: BLE001 -- fail-open
        log_event("engine", "memory_advisor_failed", tab_id=tab_id, error=str(exc)[:200], error_type=type(exc).__name__)
        result = None
    output = (result or {}).get("output") if (result or {}).get("status") == "ok" else None
    if not isinstance(output, dict) or not isinstance(output.get("needs_memory"), bool):
        log_event("engine", "memory_advisor_undecided", tab_id=tab_id, error=(result or {}).get("error"))
        return True, [message[:200]], "the advisor could not decide", "do"
    queries = [q.strip() for q in output.get("queries") or [] if isinstance(q, str) and q.strip()]
    if output["needs_memory"] and not queries:
        queries = [message[:200]]
    kind = output.get("request_kind")
    return output["needs_memory"], queries, str(output.get("why") or ""), kind if isinstance(kind, str) else "do"


async def _retry_later(query: str, tab_id: str | None) -> None:
    """A look-up that failed is made once more, out of the message's way; its result goes with the next message."""
    from app.plugins.memory_plugin import _run_memory_query

    try:
        reply = await _run_memory_query(query, expand=False, on_late=lambda text: keep_for_next(tab_id, text))
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "memory_advisor_retry_failed", tab_id=tab_id, error=f"{type(exc).__name__}: {exc}"[:200])
        return
    if not reply.get("is_error") and reply.get("text"):
        keep_for_next(tab_id, f'[Memory, query "{query}": {str(reply["text"])[:KEPT_MAX_CHARS]}]')


async def _search(query: str, tab_id: str | None = None) -> str | None:
    from app.plugins.memory_plugin import _run_memory_query

    started = time.monotonic()
    try:
        reply = await asyncio.wait_for(
            _run_memory_query(query, expand=False, soft_timeout_s=SEARCH_SOFT_S, on_late=lambda text: keep_for_next(tab_id, text)),
            SEARCH_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 -- timeouts included
        log_event("engine", "memory_advisor_search_failed", error=str(exc)[:200], error_type=type(exc).__name__,
                  ms=round((time.monotonic() - started) * 1000), query=query[:80])
        retry = asyncio.ensure_future(_retry_later(query, tab_id))
        _retries.add(retry)
        retry.add_done_callback(_retries.discard)
        return None
    log_event("engine", "memory_advisor_search_timing", ms=round((time.monotonic() - started) * 1000), query=query[:80],
              chars=len(str(reply.get("text") or "")), is_error=bool(reply.get("is_error")))
    if reply.get("is_error"):
        log_event("engine", "memory_advisor_search_refused", error=str(reply.get("text"))[:200])
        return None
    return str(reply.get("text") or "")


async def memory_block(message: str, dialogue: list[str] | None = None, tab_id: str | None = None) -> str:
    """The text block to glue to a real user message, or "" when memory is not needed or unavailable."""
    from app.login_api import is_logged_in

    message = (message or "").strip()
    if not message or not is_logged_in():
        return ""
    started = time.monotonic()
    try:
        return await asyncio.wait_for(_block(message, dialogue or [], tab_id), TOTAL_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 -- fail-open, message goes on unchanged
        log_event("engine", "memory_advisor_failed", tab_id=tab_id, error=str(exc)[:200], error_type=type(exc).__name__,
                  ms=int((time.monotonic() - started) * 1000))
        return ""


DETAIL_TEXT = {
    "full": "this matter is important to the owner: cover it fully, with the specifics he needs",
    "normal": "cover this matter at the usual level of detail",
    "brief": "this matter is of low importance to the owner: keep it short",
}


OWNER_MESSAGES = 6
OWNER_MESSAGE_CHARS = 400


def _owner_messages(workspace_dir: str, tab_id: str | None) -> list[str]:
    """The owner's own latest messages in this tab with their times, oldest first. The router's last dialogue lines can be
    nothing but reports about incoming messages (2026-11-27: "Делаем" was filed under such a report and not under the
    letter the owner had asked for)."""
    from app import dialogue_log

    entries = [e for e in dialogue_log.read_entries(workspace_dir, tab_id or "1") if e.get("role") == dialogue_log.USER]
    return [f"{e.get('ts', '')}: {str(e.get('text'))[:OWNER_MESSAGE_CHARS]}" for e in entries[-OWNER_MESSAGES:]]


async def route_block(message: str, dialogue: list[str], tab_id: str | None) -> str:
    """Track routing (2026-11-20): which matter the message belongs to; the matter's importance is raised by the
    mention (strongly by an explicit instruction); the block tells the engine to answer about THIS matter only and to
    give news on other matters as separate messages with a human lead-in. "" on any failure (fail-open)."""
    from app import track_importance as ti
    from app.memory_topics import get_current_topic, recent_topics, set_current_topic
    from app.microagents.track_route import TRACK_ROUTE
    from app.plugins.voice_api import _run_local_microagent
    from app.workspace_dir import WORKSPACE_DIR

    try:
        today, week = recent_topics(WORKSPACE_DIR)
        tracks = [{"id": t["id"], "description": (t.get("description") or "")[:160], "closed": t.get("status") == "closed",
                   "importance": ti.get(WORKSPACE_DIR, t["id"])} for t in today + week if t.get("id")]
        current = get_current_topic(WORKSPACE_DIR, tab_id)
        result = await _run_local_microagent(TRACK_ROUTE, "app.microagents.track_route", {
            "message": message, "dialogue": dialogue[-8:], "tracks": tracks, "current_id": current or "",
            "owner_messages": _owner_messages(WORKSPACE_DIR, tab_id)})
        output = (result or {}).get("output") if (result or {}).get("status") == "ok" else None
        if not isinstance(output, dict) or not isinstance(output.get("matter"), str):
            log_event("engine", "track_route_undecided", tab_id=tab_id, error=(result or {}).get("error"))
            return ""
        track_id, matter, explicit = output.get("track_id") or "", output["matter"].strip(), bool(output.get("explicit"))
        if track_id:
            importance = ti.bump(WORKSPACE_DIR, track_id, explicit)
            if tab_id:
                set_current_topic(WORKSPACE_DIR, tab_id, track_id)
            description = next((t["description"] for t in tracks if t["id"] == track_id), matter)
            what = f'an existing track ("{description}")'
        else:
            importance = ti.clamp(output.get("importance"))
            if explicit:
                importance = max(importance, ti.EXPLICIT_FLOOR)
            if tab_id:
                ti.pending_new[tab_id] = importance
            what = "a NEW matter (no open track covers it; save_info will open one)"
        level = ti.detail_level(importance)
        log_event("engine", "track_routed", tab_id=tab_id, track_id=track_id or None, matter=matter, explicit=explicit,
                  importance=round(importance, 2), detail=level)
        return (
            f'[Track routing: this message is about "{matter}" -- {what}, importance {importance:.2f}: {DETAIL_TEXT[level]}. '
            "Answer ONLY about this matter. If you have news on other matters, never weave it into this reply: give each "
            "as its own separate message that opens with a natural lead-in naming the matter, in the owner's language "
            "(for example \"Относительно вакансии…\", \"По переписке с Линет Дикерсон…\"). A short message of the "
            "owner (\"check that it went out\", \"yes\") refers to this matter, not to another one. A bare go-ahead (\"do "
            "it\", \"go on\", \"Делаем\") means the owner's OWN latest request that is not carried out yet, or the question "
            "or draft you put to him just before in answer to him -- never an offer you made in a report about an incoming "
            "letter or message that he did not answer. If you cannot tell which he means, ask in one line and do nothing.]"
        )
    except Exception as exc:  # noqa: BLE001 -- fail-open
        log_event("engine", "track_route_failed", tab_id=tab_id, error=str(exc)[:200], error_type=type(exc).__name__)
        return ""


async def _block(message: str, dialogue: list[str], tab_id: str | None) -> str:
    route_task = asyncio.ensure_future(route_block(message, dialogue, tab_id))
    try:
        text = await _block_memory(message, dialogue, tab_id)
    finally:
        route = await route_task
    return "\n".join(part for part in (route, text) if part)


async def _block_memory(message: str, dialogue: list[str], tab_id: str | None) -> str:
    started = time.monotonic()
    decided = await _decide(message, dialogue, tab_id)
    needed, queries, why = decided[:3]
    kind_text = kind_block(decided[3] if len(decided) > 3 else "do")
    if kind_text:
        log_event("engine", "request_kind_restricted", tab_id=tab_id, kind=decided[3])
    log_event("engine", "memory_advisor_decide_timing", tab_id=tab_id, ms=round((time.monotonic() - started) * 1000), needed=needed,
              queries=len(queries), dialogue_lines=len(dialogue), message_chars=len(message))
    if not needed:
        log_event("engine", "memory_advisor_not_needed", tab_id=tab_id, why=why, ms=int((time.monotonic() - started) * 1000))
        return kind_text
    search_started = time.monotonic()
    replies = await asyncio.gather(*(_search(q, tab_id) for q in queries))
    found = [(q, r) for q, r in zip(queries, replies) if r]
    log_event("engine", "memory_advisor_searched", tab_id=tab_id, why=why, queries=queries,
              answered=len(found), ms=int((time.monotonic() - started) * 1000),
              search_ms=int((time.monotonic() - search_started) * 1000))
    if not found:
        return kind_text
    parts = [f"{BLOCK_HEADER}: your memory was searched because {why or 'the message may rely on what you already know'}. "
             "This is a hint, not a restriction -- call request_info yourself for anything more.]"]
    budget = MAX_BLOCK_CHARS
    for query, reply in found:
        text = reply[:budget]
        budget -= len(text)
        parts.append(f'[Memory, query "{query}": {text}]')
        if budget <= 0:
            break
    if kind_text:
        parts.append(kind_text)
    return "\n".join(parts)
