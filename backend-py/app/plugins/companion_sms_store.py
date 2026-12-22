"""companion_sms_store -- Caroline's own local, persistent copy of every
paired phone's SMS. Exists because a phone is NOT reliably reachable the
way an IMAP server is (asleep, no signal, the companion feature briefly
disabled) -- per explicit instruction (2026-09-25), Caroline must never
make a live round-trip to a phone just to answer "what did I get?".
Instead, a background loop (companion_api.py's sms sync loop) periodically
pulls whatever's new into this file, and companion_plugin.py's
companion_list_sms_threads/companion_read_sms_thread read ONLY from here
-- instant, and correct as of the last successful sync regardless of
whether a phone happens to be reachable RIGHT NOW.

File: <workspace>/sms-store.json. Plain JSON, not a database -- matches
this codebase's own convention for small/medium local state (companion-
history-cursor.json, companion-operations.json, schedule.json, ...); a
real phone's SMS history, even over years, is small compared to what
those files already tolerate.

=== Per-device partitioning (explicit instruction, 2026-09-26) ============

Multiple phones can now be paired to the same account (see companion_api.
py's device registry). Messages are partitioned per deviceId, NOT merged
into one flat list, for a correctness reason, not just tidiness:
content://sms's threadId is a small integer LOCAL to one phone's own
database -- phone A's thread "5" and phone B's thread "5" are unrelated
conversations that happen to share a number. Mixing them into one
namespace would silently conflate two different threads. Store shape:

    {"devices": {"<deviceId>": {"phoneNumber": "...", "lastSyncedAt": "...",
                                 "lastMessageDateMs": 0, "messages": [...]}}}

Every thread/message-facing read that crosses device boundaries (the
"list everything across every paired phone" case) tags each result with
its own deviceId/phoneNumber and returns a composite thread key
(`"<deviceId>:<rawThreadId>"`) instead of the phone-local raw id alone, so
callers (companion_plugin.py) never need to separately track "which
device is this threadId even from" -- the id itself carries it.

Dedup key (within one device's own bucket): (threadId, date, type, body)
-- content://sms has no id this backend can otherwise correlate across
syncs without extra device-side plumbing; a genuine collision (two
distinct messages on the SAME phone sharing all four) is not realistically
distinguishable anyway.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.logging_setup import log_event

THREAD_KEY_SEP = ":"


def _store_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "sms-store.json"


def _empty_store() -> dict[str, Any]:
    return {"devices": {}}


def _empty_device_bucket(phone_number: str | None) -> dict[str, Any]:
    return {"phoneNumber": phone_number, "lastSyncedAt": None, "lastMessageDateMs": 0, "messages": []}


def load_store(workspace_dir: str) -> dict[str, Any]:
    path = _store_path(workspace_dir)
    if not path.exists():
        return _empty_store()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "devices" not in data or not isinstance(data["devices"], dict):
            return _empty_store()
        return data
    except Exception as exc:
        log_event("plugin:companion", "sms_store_load_failed", error=str(exc))
        return _empty_store()


def save_store(workspace_dir: str, store: dict[str, Any]) -> None:
    from app import file_writes

    try:
        file_writes.write_text_now(_store_path(workspace_dir), json.dumps(store, indent=2, ensure_ascii=False))
    except Exception as exc:
        log_event("plugin:companion", "sms_store_save_failed", error=str(exc))


async def save_store_async(workspace_dir: str, store: dict[str, Any]) -> None:
    """The sync loop's save (2026-12-23): serialised and written on a worker thread, and only when the text changed --
    the whole store written inside the event loop held it (app/file_writes.py)."""
    from app import file_writes

    try:
        await file_writes.write_json(_store_path(workspace_dir), store, indent=2, ensure_ascii=False)
    except Exception as exc:
        log_event("plugin:companion", "sms_store_save_failed", error=str(exc))


def _bucket(store: dict[str, Any], device_id: str, phone_number: str | None = None) -> dict[str, Any]:
    bucket = store["devices"].get(device_id)
    if bucket is None:
        bucket = _empty_device_bucket(phone_number)
        store["devices"][device_id] = bucket
    elif phone_number and bucket.get("phoneNumber") != phone_number:
        # The user can re-confirm/change a phone's own number in the setup
        # screen after it's already synced once -- keep the bucket's
        # messages, just refresh the label.
        bucket["phoneNumber"] = phone_number
    return bucket


def since_cursor(store: dict[str, Any], device_id: str) -> int | None:
    """The phone-side query cursor for the NEXT sync of ONE device -- None
    means "never synced this device yet, send a bootstrap batch"."""
    bucket = store["devices"].get(device_id)
    if not bucket:
        return None
    value = bucket.get("lastMessageDateMs")
    return int(value) if value else None


def merge_messages(store: dict[str, Any], device_id: str, phone_number: str | None, incoming: list[dict[str, Any]],
                   added_out: list[dict[str, Any]] | None = None) -> int:
    """Merges `incoming` (one device's dump-response message list) into
    that device's own bucket, deduped. Returns how many were genuinely new
    (for logging) -- store itself is what callers persist via save_store.
    `added_out` collects the genuinely new messages themselves."""
    bucket = _bucket(store, device_id, phone_number)
    seen = {(m.get("threadId"), m.get("date"), m.get("type"), m.get("body")) for m in bucket["messages"]}
    added = 0
    max_date = bucket.get("lastMessageDateMs") or 0
    for msg in incoming:
        key = (msg.get("threadId"), msg.get("date"), msg.get("type"), msg.get("body"))
        if key in seen:
            continue
        seen.add(key)
        bucket["messages"].append(msg)
        if added_out is not None:
            added_out.append(msg)
        added += 1
        date = msg.get("date")
        if isinstance(date, (int, float)) and date > max_date:
            max_date = date
    if added:
        bucket["messages"].sort(key=lambda m: m.get("date") or 0)
        bucket["lastMessageDateMs"] = max_date
    bucket["lastSyncedAt"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return added


def _thread_key(device_id: str, raw_thread_id: Any) -> str:
    return f"{device_id}{THREAD_KEY_SEP}{raw_thread_id}"


def split_thread_key(thread_key: str) -> tuple[str, str] | None:
    """Reverses _thread_key. None if it isn't a well-formed composite key
    (e.g. a stale/hand-typed value) -- callers treat that as "thread not
    found", not a crash."""
    if THREAD_KEY_SEP not in thread_key:
        return None
    device_id, _, raw_id = thread_key.partition(THREAD_KEY_SEP)
    if not device_id or not raw_id:
        return None
    return device_id, raw_id


def _threads_for_device(bucket: dict[str, Any], device_id: str, unread_only: bool, sub_id: int | None = None) -> list[dict[str, Any]]:
    """`sub_id` (2026-12-17, two SIMs in one phone): only the messages of that SIM. Each thread's phoneNumber is the
    number of the SIM its latest message came to or went from (the phone's own number for a message with no SIM)."""
    by_thread: dict[Any, dict[str, Any]] = {}
    for msg in bucket["messages"]:
        if sub_id is not None and msg.get("subId") != sub_id:
            continue
        raw_thread_id = msg.get("threadId")
        entry = by_thread.setdefault(
            raw_thread_id,
            {
                "threadId": _thread_key(device_id, raw_thread_id),
                "phoneNumber": bucket.get("phoneNumber"),
                "address": msg.get("address"),
                "snippet": None,
                "date": 0,
                "unreadCount": 0,
            },
        )
        if not msg.get("read", True):
            entry["unreadCount"] += 1
        date = msg.get("date") or 0
        if date >= entry["date"]:
            entry["date"] = date
            entry["snippet"] = (msg.get("body") or "")[:200]
            entry["address"] = msg.get("address") or entry["address"]
            entry["phoneNumber"] = msg.get("simNumber") or bucket.get("phoneNumber")
    threads = sorted(by_thread.values(), key=lambda t: t["date"], reverse=True)
    if unread_only:
        threads = [t for t in threads if t["unreadCount"] > 0]
    return threads


def list_threads(store: dict[str, Any], device_id: str, unread_only: bool = False, sub_id: int | None = None) -> list[dict[str, Any]]:
    """Threads for ONE device only (and, with `sub_id`, one SIM of it) -- each entry's threadId is already the
    composite key (device-scoped), ready to hand straight to
    list_messages/companion_read_sms_thread."""
    bucket = store["devices"].get(device_id)
    if not bucket:
        return []
    return _threads_for_device(bucket, device_id, unread_only, sub_id)


def last_sim_for_address(store: dict[str, Any], address: str) -> tuple[str, int] | None:
    """(deviceId, subId) of the latest message with this address that names its SIM, across every paired phone: the
    SIM the conversation goes on, which an answer goes out from (2026-12-17). Matched by the last 10 digits."""
    wanted = "".join(ch for ch in str(address) if ch.isdigit())[-10:]
    if not wanted:
        return None
    best: tuple[int, str, int] | None = None
    for device_id, bucket in store["devices"].items():
        for msg in bucket["messages"]:
            sub_id = msg.get("subId")
            if not isinstance(sub_id, int):
                continue
            if "".join(ch for ch in str(msg.get("address") or "") if ch.isdigit())[-10:] != wanted:
                continue
            date = msg.get("date") or 0
            if best is None or date > best[0]:
                best = (date, device_id, sub_id)
    return (best[1], best[2]) if best else None


def list_all_threads(store: dict[str, Any], unread_only: bool = False) -> list[dict[str, Any]]:
    """Threads across EVERY paired device, merged into one list (each
    entry still carries its own phoneNumber and a device-scoped
    threadId) -- the default when a caller doesn't name one phone."""
    threads: list[dict[str, Any]] = []
    for device_id in store["devices"]:
        threads.extend(_threads_for_device(store["devices"][device_id], device_id, unread_only))
    threads.sort(key=lambda t: t["date"], reverse=True)
    return threads


def list_messages(store: dict[str, Any], thread_key: str) -> list[dict[str, Any]] | None:
    """None if thread_key isn't a well-formed composite key or names a
    device this store has no bucket for -- distinct from "empty thread"
    (an empty list), so callers can report "not found" accurately."""
    split = split_thread_key(thread_key)
    if split is None:
        return None
    device_id, raw_thread_id = split
    bucket = store["devices"].get(device_id)
    if not bucket:
        return None
    return [
        {"from": m.get("address"), "body": m.get("body"), "date": m.get("date"), "type": m.get("type"),
         "phoneNumber": m.get("simNumber") or bucket.get("phoneNumber")}
        for m in bucket["messages"]
        if str(m.get("threadId")) == str(raw_thread_id)
    ]


def search_messages(store: dict[str, Any], query: str | None = None, address: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """Full-text (case-insensitive substring) search over EVERY paired
    device's already-synced messages -- instant, no phone round trip. Per
    a real incident (2026-10-07): companion_search_sms (the live, two-phase
    device query) was the ONLY way to search by content, even though this
    module's own docstring already said "try the local copy first" --
    there was simply no local search to try. This is that missing piece;
    companion_plugin.py's companion_search_sms_local is its tool surface.
    query alone, address alone, or both narrow the results; neither given
    returns every message (most recent first), capped at limit."""
    q = (query or "").strip().lower()
    addr = (address or "").strip()
    results: list[dict[str, Any]] = []
    for device_id, bucket in store["devices"].items():
        for msg in bucket["messages"]:
            if q and q not in (msg.get("body") or "").lower():
                continue
            if addr and addr not in (msg.get("address") or ""):
                continue
            results.append({
                "threadId": _thread_key(device_id, msg.get("threadId")),
                "phoneNumber": msg.get("simNumber") or bucket.get("phoneNumber"),
                "from": msg.get("address"),
                "body": msg.get("body"),
                "date": msg.get("date"),
                "type": msg.get("type"),
            })
    results.sort(key=lambda m: m.get("date") or 0, reverse=True)
    return results[:limit]


def last_synced_at(store: dict[str, Any], device_id: str | None = None) -> str | None:
    """With a device_id, that device's own last sync time. Without one,
    the OLDEST of every paired device's last sync (the honest answer to
    "is everything I'm about to show you fresh" when aggregating -- one
    stale device shouldn't be hidden behind another device's fresh
    timestamp)."""
    if device_id is not None:
        bucket = store["devices"].get(device_id)
        return bucket.get("lastSyncedAt") if bucket else None
    timestamps = [b.get("lastSyncedAt") for b in store["devices"].values() if b.get("lastSyncedAt")]
    return min(timestamps) if timestamps else None
