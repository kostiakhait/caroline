"""Her state kept in step with the server (owner, 2026-12-27: «Синхронизировать их с сервером»): the rules, her schedule,
the owner's calendar, the matters he dismissed and the importance of the tracks are the same on every machine of the
account. The local files stay what every module reads and writes; the server (Camerlengo's own store of the account,
var:*Mine under state/<store>) holds the shared copy.

How two copies become one, record by record (never file by file):
- every record has an id; the copy changed last wins. When a record was changed is what this machine saw: a new version
  of it is stamped with the moment of the sync that first sees it (state-sync.json keeps what was seen);
- a record goes away only by an explicit deletion -- the schedule's tombstones (reminder_tombstones.py), or the ids a
  store's own save drops (removed()). A record that is simply not in a file is not deleted: it comes back from the
  server, so a writer that saves a list it read before a sync cannot delete what the sync brought;
- a record put back to a version it had before (that same writer) is not a change: the newer version stays;
- the owner's CalDAV events are not shared: each machine reads his CalDAV itself.

When: right after a store is written (changed()) and on every tick of the schedule's own loop (scheduler_plugin). With
no server, nothing is lost: what changed here goes up on the next sync that reaches it.

Who acts: a reminder, an event's alarm and a question belong to the machine they were made on (app/machine.py); the
sync stamps a record that is new here with this machine before it goes up."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app import machine
from app.logging_setup import log_event

STATE_FILE = "state-sync.json"
SERVER_PATH = "state/{name}"
PREVIOUS_KEPT = 5           # versions of a record remembered, to know a write of an old one for what it is

_meta_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_running: dict[str, asyncio.Task[Any]] = {}
_again: set[str] = set()


@dataclass
class Store:
    name: str
    path: Callable[[str], Path]
    to_records: Callable[[Any], dict[str, dict[str, Any]]]        # the file's content -> id: record (shared ones only)
    from_records: Callable[[Any, dict[str, dict[str, Any]]], Any]  # the file's content, the records -> the new content
    lock: Callable[[], Any] | None = None
    stamped: bool = False                                          # records carry the machine that acts on them
    tombstones: Callable[[str], set[str]] | None = None            # ids deleted by the store's own means
    on_deleted: Callable[[str, str], None] | None = None


def _hash(record: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


# --- the stores ---------------------------------------------------------------------------------------------------------

def _by_id(items: Any) -> dict[str, dict[str, Any]]:
    return {str(r["id"]): r for r in items if isinstance(r, dict) and r.get("id")} if isinstance(items, list) else {}


def _keep_order(old: Any, records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The records in the file's own order, new ones after."""
    order = [str(r.get("id")) for r in old if isinstance(r, dict)] if isinstance(old, list) else []
    out = [records[i] for i in order if i in records]
    seen = set(order)
    return out + [r for i, r in records.items() if i not in seen]


def _rules_path(workspace_dir: str) -> Path:
    from app import instruction_memory

    return instruction_memory._path(workspace_dir)


def _schedule_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "schedule.json"


def _schedule_tombstones(workspace_dir: str) -> set[str]:
    from app import reminder_tombstones

    return reminder_tombstones.cancelled_ids(workspace_dir)


def _schedule_deleted(workspace_dir: str, reminder_id: str) -> None:
    from app import reminder_tombstones

    reminder_tombstones.mark_cancelled(workspace_dir, reminder_id)


def _calendar_path(workspace_dir: str) -> Path:
    from app import user_calendar

    return user_calendar._path(workspace_dir)


def _calendar_shared(event: dict[str, Any]) -> bool:
    return not str(event.get("source") or "").startswith("caldav:")


def _calendar_to(raw: Any) -> dict[str, dict[str, Any]]:
    events = raw.get("events") if isinstance(raw, dict) else None
    return {i: e for i, e in _by_id(events).items() if _calendar_shared(e)}


def _calendar_from(raw: Any, records: dict[str, dict[str, Any]]) -> Any:
    events = raw.get("events") if isinstance(raw, dict) else None
    events = events if isinstance(events, list) else []
    own = [e for e in events if isinstance(e, dict) and e.get("id") and not _calendar_shared(e)]
    shared = _keep_order([e for e in events if isinstance(e, dict) and _calendar_shared(e)], records)
    return {**(raw if isinstance(raw, dict) else {}), "events": shared + own}


def _calendar_lock():
    from app import user_calendar

    return user_calendar._lock


def _matters_path(workspace_dir: str) -> Path:
    from app import matters

    return matters._path(workspace_dir)


def _matter_id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _matters_to(raw: Any) -> dict[str, dict[str, Any]]:
    items = raw.get("dismissed") if isinstance(raw, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("text"):
            out[_matter_id(str(item["text"]))] = item
    return out


def _matters_from(raw: Any, records: dict[str, dict[str, Any]]) -> Any:
    from app import matters

    kept = sorted(records.values(), key=lambda d: float(d.get("at") or 0))[-matters.DISMISSED_KEPT:]
    return {**(raw if isinstance(raw, dict) else {}), "dismissed": kept}


def _matters_lock():
    from app import matters

    return matters._lock


def _tracks_path(workspace_dir: str) -> Path:
    from app import track_importance

    return track_importance._path(workspace_dir)


def _tracks_to(raw: Any) -> dict[str, dict[str, Any]]:
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


STORES: dict[str, Store] = {s.name: s for s in (
    Store("rules", _rules_path, _by_id, _keep_order),
    Store("schedule", _schedule_path, _by_id, _keep_order, stamped=True,
          tombstones=_schedule_tombstones, on_deleted=_schedule_deleted),
    Store("calendar", _calendar_path, _calendar_to, _calendar_from, lock=_calendar_lock, stamped=True),
    Store("matters", _matters_path, _matters_to, _matters_from, lock=_matters_lock),
    Store("tracks", _tracks_path, _tracks_to, lambda _raw, records: dict(records)),
)}


# --- what this machine has seen -----------------------------------------------------------------------------------------

def _meta_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / STATE_FILE


def _load_meta(workspace_dir: str) -> dict[str, dict[str, dict[str, Any]]]:
    try:
        data = json.loads(_meta_path(workspace_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_meta(workspace_dir: str, meta: dict[str, Any]) -> None:
    path = _meta_path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def removed(workspace_dir: str, name: str, ids: set[str] | list[str]) -> None:
    """A store's own save dropped these records: they are deleted on every machine."""
    ids = [str(i) for i in ids if i]
    if not ids:
        return
    with _meta_lock:
        meta = _load_meta(workspace_dir)
        seen = meta.setdefault(name, {})
        now = _now_ms()
        for record_id in ids:
            seen[record_id] = {"d": True, "t": now}
        _save_meta(workspace_dir, meta)
    changed(workspace_dir, name)


def ids_in_file(workspace_dir: str, name: str) -> set[str]:
    """The shared ids the store's file holds now (for a store's save to tell what it drops)."""
    store = STORES[name]
    raw = _read(store.path(workspace_dir))
    return set(store.to_records(raw)) if raw is not None else set()


# --- one sync ------------------------------------------------------------------------------------------------------------

def _read(path: Path) -> Any | None:
    """The file's content; None when it is missing or cannot be read (then nothing is concluded from it)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, content: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".sync-tmp")
    text = json.dumps(content, indent=2, ensure_ascii=False) + "\n"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    from app import file_mirror

    file_mirror.note_written(path, text)


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def merge(workspace_dir: str, store: Store, server: dict[str, dict[str, Any]], now: int | None = None
          ) -> tuple[dict[str, dict[str, Any]], bool]:
    """Merges the server's copy into the local file and the local one into the result. Returns (the copy the server is
    to hold, whether the file was written). Runs without awaiting: no other writer of the file runs in between."""
    now = now if now is not None else _now_ms()
    path = store.path(workspace_dir)
    with (store.lock() if store.lock else _NoLock()), _meta_lock:
        raw = _read(path)
        if raw is None and path.exists():
            return server, False                       # a file that cannot be read is left alone, the server too
        local = store.to_records(raw) if raw is not None else {}
        meta_all = _load_meta(workspace_dir)
        seen = meta_all.setdefault(store.name, {})
        mine = machine.machine_id(workspace_dir)
        tombstones = store.tombstones(workspace_dir) if store.tombstones else set()
        ours: dict[str, dict[str, Any]] = {}
        for record_id, record in local.items():
            if record_id in tombstones:
                continue
            m = seen.get(record_id)
            h = _hash(record)
            if m is None or m.get("d"):
                if m is None and record_id in server:
                    ours[record_id] = {"r": record, "t": 0}          # first meeting: the shared copy is the one
                    continue
                if store.stamped and not record.get(machine.FIELD):
                    record = {**record, machine.FIELD: mine}
                ours[record_id] = {"r": record, "t": now}
            elif h == m.get("h"):
                ours[record_id] = {"r": record, "t": int(m.get("t") or 0)}
            elif h in (m.get("p") or []):
                ours[record_id] = {"r": record, "t": 0}              # an old version written back: not a change
            else:
                ours[record_id] = {"r": record, "t": now}
        for record_id in tombstones:
            m = seen.get(record_id) or {}
            ours[record_id] = {"d": True, "t": int(m.get("t") or now) if m.get("d") else now}
        for record_id, m in seen.items():
            if m.get("d") and record_id not in ours:
                ours[record_id] = {"d": True, "t": int(m.get("t") or now)}
        result: dict[str, dict[str, Any]] = {}
        for record_id in set(ours) | set(server):
            a, b = ours.get(record_id), server.get(record_id)
            pick = a if b is None or (a is not None and int(a.get("t") or 0) > int(b.get("t") or 0)) else b
            result[record_id] = pick
        records = {i: e["r"] for i, e in result.items() if not e.get("d") and isinstance(e.get("r"), dict)}
        wrote = False
        if raw is not None or records:
            content = store.from_records(raw if raw is not None else ([] if store.name in ("rules", "schedule") else {}),
                                         records)
            if content != raw:
                _write(path, content)
                wrote = True
        for record_id, entry in result.items():
            if entry.get("d"):
                if record_id in local and record_id not in tombstones and store.on_deleted:
                    store.on_deleted(workspace_dir, record_id)
                seen[record_id] = {"d": True, "t": int(entry.get("t") or 0)}
                continue
            h = _hash(entry["r"])
            old = seen.get(record_id) or {}
            previous = [p for p in ([old.get("h")] + list(old.get("p") or [])) if p and p != h][:PREVIOUS_KEPT]
            if record_id in local and _hash(local[record_id]) not in (h, old.get("h")):
                previous = ([_hash(local[record_id])] + previous)[:PREVIOUS_KEPT]
            seen[record_id] = {"h": h, "p": previous, "t": int(entry.get("t") or 0)}
        _save_meta(workspace_dir, meta_all)
    if wrote:
        log_event("engine", "state_sync_local_written", store=store.name, records=len(records))
    return result, wrote


async def sync_store(workspace_dir: str, name: str) -> bool:
    """One store: the server's copy read, merged, written back when it differs. False when the server was not reached."""
    from app.plugins import companion_api

    store = STORES[name]
    key = SERVER_PATH.format(name=name)
    try:
        value = await companion_api.get_mine(key)
    except Exception as exc:  # noqa: BLE001 -- no server: what changed here goes up next time
        log_event("engine", "state_sync_read_failed", store=name, error=f"{type(exc).__name__}: {exc}"[:200])
        return False
    server = value.get("items") if isinstance(value, dict) and isinstance(value.get("items"), dict) else {}
    result, _wrote = merge(workspace_dir, store, server)
    if result != server:
        try:
            await companion_api.set_mine(key, {"v": 1, "items": result})
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "state_sync_write_failed", store=name, error=f"{type(exc).__name__}: {exc}"[:200])
            return False
        log_event("engine", "state_sync_pushed", store=name, records=len(result))
    return True


async def sync_all(workspace_dir: str) -> None:
    for name in STORES:
        await sync_store(workspace_dir, name)


def _signed_in() -> bool:
    try:
        from app import login_api

        return bool(login_api.is_logged_in())
    except Exception:  # noqa: BLE001
        return False


def _start(workspace_dir: str, name: str | None) -> None:
    key = name or "*"
    task = _running.get(key)
    if task is not None and not task.done():
        _again.add(key)
        return

    async def run() -> None:
        while True:
            _again.discard(key)
            try:
                if name:
                    await sync_store(workspace_dir, name)
                else:
                    await sync_all(workspace_dir)
            except Exception as exc:  # noqa: BLE001 -- the next tick tries again
                log_event("engine", "state_sync_failed", store=key, error=f"{type(exc).__name__}: {exc}"[:200])
            if key not in _again:
                return

    _running[key] = asyncio.ensure_future(run())


def tick(workspace_dir: str) -> None:
    """From the schedule's loop: every store, once per tick (a sync still running is not started twice)."""
    global _loop
    try:
        _loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _signed_in():
        _start(workspace_dir, None)


def changed(workspace_dir: str, name: str) -> None:
    """A store was written: its sync starts now. Safe from any thread; nothing happens before the loop has ticked."""
    loop = _loop
    if loop is None or loop.is_closed():
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        if _signed_in():
            _start(workspace_dir, name)
    else:
        loop.call_soon_threadsafe(lambda: _signed_in() and _start(workspace_dir, name))
