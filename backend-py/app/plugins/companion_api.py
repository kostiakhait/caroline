"""companion_api -- low-level client + operation engine for the Caroline
Android companion app's wire protocol (see the caroline-android-companion
plan). Every call to the phone goes through Camerlengo's session-scoped
variable commands (`var:getMine`/`var:setMine`/`var:getAllMine`/
`var:deleteMine`, all `auth="user_role"`, deployed 2026-09-10), which
auto-prefix every path with the caller's own `caroline/<sw_login>/`
namespace server-side -- this module never builds that prefix itself and
never sees the login.

Split out from companion_plugin.py the same way notes_api.py is split from
notes_plugin.py: the raw request/response plumbing and the operation
engine here, the model-facing tool definitions and their SW-login gating
there.

Auth: a fresh v2 session is minted per call via login_api.get_v2_session()
(same "refresh fresh, never persist the token" choice login_api.py already
made). One automatic retry with a new session on SessionExpiredError,
mirroring notes_api.SessionManager.with_session.

=== Wait/retry protocol (explicit instruction, 2026-09-10) =================

Every companion operation (an SMS send, or a request/response lookup like
listing SMS threads or contacts) is TRANSACTIONAL and two-phase, and NEVER
gives up on its own -- only an explicit user cancel (Stop / stop_operation)
ends it early:

  Phase 1 -- awaiting ACCEPT. The request is written to its own path (e.g.
  sms/outbox/<id>). We poll that SAME path every PHASE1_POLL_INTERVAL_S
  (60s), forever, for the phone to merge a `status: "accepted"` field into
  it (in place -- confirmed no read/write race, since the backend never
  writes that path again after creating it). No timeout in this phase, no
  "phone looks offline" short-circuit -- we just keep checking.

  Phase 2 -- awaiting RESULT. Starts the moment accept is observed. Polls
  a SEPARATE result path (e.g. sms/outbox_result/<id>) on a backoff: an
  immediate check, then 20s, then 40s (cumulative), then every 60s after
  that, capped at PHASE2_BUDGET_S (10 minutes) counted from the ORIGINAL
  ack time (persisted -- see below), not from whenever this process
  happens to be running. If the budget elapses with no result, the
  operation ends in error.

Every operation is journaled to a LOCAL file (companion-operations.json,
same pattern as schedule.json/tab-continuity-*.json -- explicit
instruction: this is Caroline's own bookkeeping, not something to round-
trip through Camerlengo) the moment it starts, updated when accept lands,
and removed when it finally resolves (success, error, or cancel) -- so a
backend restart mid-operation doesn't silently lose it. On startup,
resume_companion_operations() replays the journal: for each still-open
entry it first checks the CURRENT state in Camerlengo (the phone may have
already answered while the backend was down) before resuming the wait
from whatever phase it was in, using the persisted ack time unchanged.
Since the original tool call (and its operation_id) is gone after a
restart, a resumed operation's eventual outcome is delivered as a
PROACTIVE message into the tab that started it, not a tool return.

An explicit cancel (ChatSession.stop() -> operations.py's
REGISTRY.cancel_for_tab(), or a resumed operation's own cancel path) must
also reach the phone -- the corresponding Camerlengo path is deleted so
the phone doesn't act on a cancelled request or write a result into the
void, and the journal entry is removed.

=== Multi-phone support (explicit instruction, 2026-09-26) =================

More than one phone can be paired to the same SquirrelWisdom account at
once. Every path a phone touches (SMS outbox, SMS sync, contacts requests)
is namespaced under `devices/<deviceId>/...` -- deviceId is a random UUID
the phone generates once on first setup and persists forever (NOT the
phone number: Android frequently can't report a real number at all, so it
can't be a stable key). Each phone also writes a periodic heartbeat to
`devices/<deviceId>/info = {"phoneNumber", "lastSeenAt", "model"}`, which
is the single source of truth this module reads to answer "what phones
are paired and what are their numbers" (list_devices/resolve_device
below). Because every phone only ever reads/writes its OWN devices/<id>/
subtree, two phones on one account never race on the same path -- the
race that existed before this namespacing (both phones seeing the same
flat sms/outbox/<opId> and potentially both sending) is now structurally
impossible, not just guarded against.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shutil
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from app.login_api import get_v2_session, is_logged_in
from app.logging_setup import log_event
from app.plugins.companion_contacts_store import load_store as load_contacts_store
from app.plugins.companion_contacts_store import replace_device_contacts
from app.plugins.companion_contacts_store import save_store_async as save_contacts_store_async
from app.plugins import _phone_bridge as phone
from app.plugins.companion_sms_store import load_store, merge_messages, save_store_async, since_cursor
from app.plugins.sw_api import SessionExpiredError, SwApiError, call_v2
from app.task_supervisor import supervise

# --- multi-phone support (explicit instruction, 2026-09-26) -----------------
# Multiple phones can now be paired to one account. Every wire path a phone
# touches (sms outbox, sms sync, contacts requests) lives under
# devices/<deviceId>/... -- see list_devices/resolve_device below and this
# module's own docstring for the paths a device registers itself at.
DEVICE_STALE_AFTER_S = 300.0  # no heartbeat in 5 minutes -> reported offline (still a known/addressable device)

# --- tunables (explicit instruction, 2026-09-10) ---------------------------
PHASE1_POLL_INTERVAL_S = 60.0  # accept-wait cadence -- forever, never gives up
PHASE2_BUDGET_S = 600.0  # 10 minutes, counted from the ack time, not resumed-process start


def _phase2_backoff_delays():
    """20s, 40s (cumulative), then every 60s -- both the "check for a
    result" cadence and the report_progress cadence (no separate faster
    poll underneath it)."""
    yield 20.0
    yield 20.0
    while True:
        yield 60.0


# --- SMS local-copy sync (explicit instruction, 2026-09-25) -----------------
# Deliberately NOT the phase1/phase2 protocol above -- that's built for a
# model tool call the caller keeps checking on indefinitely (Phase 1 never
# times out on purpose). This is an unattended BACKGROUND job with no one
# waiting on it: if the phone doesn't answer within a bounded window, this
# attempt just gives up and tries again next interval -- never piles up an
# indefinite wait, never needs the operations-journal/restart-resume
# machinery request_response() has (nothing is lost by abandoning one
# attempt; the next one re-asks for everything since the last SUCCESSFUL
# sync, not since this attempt started).
# How often a sync is attempted is the owner's setting sms.check_every_minutes (app/owner_settings.py).
SMS_SYNC_RESPONSE_WAIT_S = 45.0  # how long one attempt waits for the phone to answer before giving up
SMS_SYNC_POLL_INTERVAL_S = 5.0  # matches the Android service's own poll tick -- no point checking faster


# The tabs/<tabId>/inbox drain + tabs/<tabId>/history sync loop cadence --
# unrelated to the phase1/phase2 protocol above; this is how often the
# background loop wakes up to check for phone-originated inbox messages
# and push any new outgoing history. Lowered 10.0 -> 3.0 per explicit
# instruction (2026-09-15) -- the phone's own poll interval was dropped to
# match (see the Android app's ChatViewModel/TabsViewModel), and there's
# no point the app polling faster than this loop could ever produce a new
# synced value.
INBOX_LOOP_INTERVAL_S = 3.0


ReportProgress = Callable[[Any], None] | None


class PhoneUnreachableError(Exception):
    """Phase 2's budget elapsed with no result -- the phone accepted the
    request but never finished it in time."""


class UnknownDeviceError(Exception):
    """A `fromNumber` argument didn't match any paired device."""

    def __init__(self, phone_number: str, devices: "list[dict[str, Any]]"):
        self.phone_number = phone_number
        self.devices = devices
        super().__init__(f"No paired phone matches '{phone_number}'.")


class AmbiguousDeviceError(Exception):
    """No phone number was given and more than one device is paired."""

    def __init__(self, devices: "list[dict[str, Any]]"):
        self.devices = devices
        super().__init__("More than one phone is paired; a phone number is required to pick one.")


class NoPairedDeviceError(Exception):
    """No phone number was given and zero devices are paired at all."""


# --- raw var:*Mine client ----------------------------------------------------

# A v2 session is reused across calls until the server says it expired: minting
# one per call cost ~3s each (a full user:verify round trip), which made any
# multi-write sync (a whole history window) take minutes. The one automatic
# retry on SessionExpiredError below re-mints, so a stale cached token can
# only ever cost one extra call.
_cached_session: str | None = None


async def _call(command: str, **extra: Any) -> dict[str, Any]:
    """One var:*Mine call, reusing the cached v2 session and retried once
    with a fresh one on an expired session."""
    global _cached_session
    if _cached_session is None:
        _cached_session = await get_v2_session()
    try:
        return await call_v2(command, session=_cached_session, **extra)
    except SessionExpiredError:
        log_event("plugin:companion", "v2_session_expired_retrying", command=command)
        _cached_session = await get_v2_session()
        return await call_v2(command, session=_cached_session, **extra)


async def get_mine(path: str) -> Any | None:
    """Reads one leaf value from the caller's own tree. None if it doesn't
    exist yet (Camerlengo returns an ERROR_ELEMENT_NOT_EXIST / "no such
    variable found" for a missing path -- a normal, expected state here,
    not a failure)."""
    try:
        result = await _call("var:getMine", path=path)
    except SwApiError as exc:
        if "no such variable" in str(exc).lower():
            return None
        raise
    return result.get(".value")


async def get_all_mine(path: str = "") -> dict[str, Any]:
    """Reads a whole subtree as a dict ({} if the subtree doesn't exist
    yet). `path` is relative to the caller's own namespace root.

    Reads ONLY the .vlist living directly AT `path` -- never that node's
    own child namespaces (see list_mine below for those). A value written
    one level deeper, e.g. `f"{path}/<id>/info"`, is invisible to this
    call no matter how deep it actually is -- confirmed live as the exact
    cause of list_devices() always seeing zero paired phones (see
    list_mine's own docstring)."""
    try:
        result = await _call("var:getAllMine", path=path)
    except SwApiError as exc:
        if "no such variable" in str(exc).lower():
            return {}
        raise
    value = result.get(".value")
    return value if isinstance(value, dict) else {}


async def list_mine(path: str = "") -> list[str]:
    """Names of the immediate CHILD namespaces (sub-folders) directly under
    `path` -- e.g. list_mine("devices") returns every paired phone's
    deviceId, regardless of whether anything was ever written directly ON
    the "devices" node itself (get_all_mine("devices") would stay {} in
    that case -- see its own docstring). Added 2026-09-29 alongside the
    matching reforce server command (var:listMine) specifically to fix
    list_devices(): the Android companion writes each phone's heartbeat to
    devices/<deviceId>/info, one level below where a device's own id would
    need to sit for get_all_mine to see it directly, and there was no
    existing v2 command that could answer "what child paths exist here" at
    all before this one. Confirmed live: 2 real paired phones existed on
    disk the whole time get_all_mine("devices") was returning {}."""
    try:
        result = await _call("var:listMine", path=path)
    except SwApiError as exc:
        if "no such variable" in str(exc).lower():
            return []
        raise
    value = result.get(".value")
    return value if isinstance(value, list) else []


async def set_mine(path: str, value: Any) -> None:
    await _call("var:setMine", path=path, value=value)


async def delete_mine(path: str) -> None:
    await _call("var:deleteMine", path=path)


async def _safe_delete(path: str) -> None:
    try:
        await delete_mine(path)
    except Exception as exc:  # noqa: BLE001 -- best effort, cleanup must never throw
        log_event("plugin:companion", "cleanup_delete_failed", path=path, error=str(exc))


# --- device registry (multi-phone support) -----------------------------------

def _digits_only(number: str) -> str:
    return "".join(ch for ch in number if ch.isdigit())


async def list_devices() -> list[dict[str, Any]]:
    """Every paired phone, read live from the device registry (no local
    caching -- this is cheap, and staleness would only ever be wrong in
    the direction of hiding a phone that just paired). `online` is a
    best-effort hint from heartbeat recency, not a guarantee.

    Bug fix (2026-09-29), confirmed live from a real incident: this used
    to call get_all_mine("devices") expecting {deviceId: {phoneNumber,
    model, lastSeenAt}} directly -- but the Android companion writes each
    phone's heartbeat to devices/<deviceId>/info, one level deeper (see
    this module's own "Multi-phone support" docstring, and
    CompanionOpsService.kt's matching comment), and get_all_mine only ever
    reads a .vlist living directly at the given path, never a child
    namespace's own contents. Nothing was ever written directly ON the
    "devices" node itself, so this always returned {} regardless of how
    many phones were actually paired and heartbeating -- confirmed live:
    2 real devices existed in the registry (one an emulator, one a real
    paired phone with a heartbeat minutes old) the whole time this
    reported none. Two-step fix, matching the actual on-disk shape: list
    the device ids as child namespace names (list_mine, the new v2
    command this required -- there was no existing way to enumerate them
    at all), then fetch each one's own info leaf individually. Concurrent,
    not sequential -- a handful of phones at most, same "simplest correct
    thing" call already made for this exact shape in _contacts_request."""
    # return_exceptions=True (bug fix 2026-10-05, confirmed live): a lingering
    # empty namespace (e.g. an unpaired device whose leaves were deleted but
    # whose directory wasn't) can make this ONE device's get_mine raise
    # instead of cleanly returning None -- without this, asyncio.gather's
    # default behavior lets that single bad entry kill visibility into every
    # OTHER, perfectly healthy paired device, which took down companion_sms_
    # send for the user's real phone. A per-device failure is logged and
    # skipped, never allowed to hide the rest of the registry.
    device_ids = await list_mine("devices")
    infos = await asyncio.gather(*(get_mine(f"devices/{device_id}/info") for device_id in device_ids), return_exceptions=True)
    now_ms = time.time() * 1000
    devices = []
    for device_id, info in zip(device_ids, infos):
        if isinstance(info, BaseException):
            log_event("plugin:companion", "list_devices_info_lookup_failed", device_id=device_id, error=str(info))
            continue
        if not isinstance(info, dict):
            continue
        last_seen = info.get("lastSeenAt")
        online = isinstance(last_seen, (int, float)) and (now_ms - last_seen) / 1000.0 < DEVICE_STALE_AFTER_S
        devices.append({
            "deviceId": device_id,
            "phoneNumber": info.get("phoneNumber"),
            "model": info.get("model"),
            "lastSeenAt": last_seen,
            "online": online,
            "sims": _sims_of(info),
            "app": info.get("app"),
        })
    # RoCat for Android takes over the companion app (PLAN-ANDROID 6.5): while both are on one phone, only RoCat answers,
    # or a text would go out twice; the companion of a number RoCat has is left out.
    rocat_numbers = {_digits_only(str(d["phoneNumber"])) for d in devices if d.get("app") == "rocat" and d.get("phoneNumber")}
    devices = [d for d in devices if d.get("app") == "rocat" or not d.get("phoneNumber")
               or _digits_only(str(d["phoneNumber"])) not in rocat_numbers]
    # RoCat on a phone (app/plugins/_phone_bridge.py) is a device of its own: listed before its first heartbeat too
    from app.workspace_dir import WORKSPACE_DIR  # noqa: PLC0415

    local_id = phone.local_device_id(WORKSPACE_DIR)
    if local_id and all(d["deviceId"] != local_id for d in devices):
        try:
            me = await phone.info()
            devices.append({"deviceId": local_id, "phoneNumber": me.get("phoneNumber"), "model": me.get("model"),
                            "lastSeenAt": int(now_ms), "online": True, "sims": _sims_of(me), "app": "rocat"})
        except Exception as exc:  # noqa: BLE001 -- the paired phones are listed all the same
            log_event("plugin:companion", "local_phone_info_failed", error=str(exc))
    devices.sort(key=lambda d: d.get("phoneNumber") or "")
    return devices


async def remove_device(device_id: str) -> None:
    """Un-pairs a device: deletes its WHOLE devices/<id>/ namespace server-
    side via var:deleteNamespaceMine.

    Bug fix (2026-10-05), confirmed live: this used to delete only the
    leaves known to persist in steady state (info, sms/sync_request/
    response), reasoning that a leftover EMPTY sub-namespace was purely
    cosmetic clutter list_devices() would never see. That was wrong --
    list_mine("devices") enumerates the namespace itself, not its leaves,
    so the emptied-but-still-existing directory kept showing up in every
    list_devices() call forever, and get_mine() on its now-missing info
    leaf raised instead of the expected clean None on at least one real
    occasion -- which companion_sms_send's own exception handling doesn't
    catch, taking down SMS sending to the OTHER, perfectly healthy paired
    phone too (see list_devices()'s own return_exceptions=True fix, added
    alongside this one as defense in depth -- that fix keeps one bad
    device from hiding the rest even if a stray namespace shows up again
    some other way, but removing it properly here is the actual fix)."""
    await _call("var:deleteNamespaceMine", path=f"devices/{device_id}")


def _sims_of(info: dict[str, Any]) -> list[dict[str, Any]]:
    """The SIM cards a phone reports in its heartbeat (2026-12-17: two SIMs in one phone), each
    {subId, slot, number, carrier, name, defaultSms}; [] for a phone that reports none (an older app)."""
    sims = info.get("sims")
    if not isinstance(sims, list):
        return []
    return [s for s in sims if isinstance(s, dict) and isinstance(s.get("subId"), int)]


def _same_number(a: Any, b: Any) -> bool:
    """Two numbers are the same by their last 10 digits (+country code, spaces and dashes aside)."""
    da, db = _digits_only(str(a or ""))[-10:], _digits_only(str(b or ""))[-10:]
    return bool(da) and da == db


def device_numbers(device: dict[str, Any]) -> list[str]:
    """Every number a paired phone can send from: its own and each SIM's, without repeats."""
    numbers: list[str] = []
    for number in [device.get("phoneNumber")] + [s.get("number") for s in device.get("sims") or []]:
        if number and not any(_same_number(number, n) for n in numbers):
            numbers.append(str(number))
    return numbers


def sim_by_sub_id(device: dict[str, Any], sub_id: Any) -> dict[str, Any] | None:
    return next((s for s in device.get("sims") or [] if s.get("subId") == sub_id), None)


async def resolve_device(phone_number: str | None) -> dict[str, Any]:
    """Resolves a `fromNumber` tool argument to one paired device, matched
    on the last 10 digits (tolerant of +country-code/spacing/formatting
    differences between however the model or a saved contact wrote the
    number and however the phone reported its own).

    A phone with two SIMs (2026-12-17) answers to the number of either: the
    device returned then carries "sim", the SIM of that number, which
    companion_sms_send sends from. A match on the phone's own number gets the
    SIM of that number too when the phone reports one.

    No phone_number given: the only paired device if there's exactly one
    (AmbiguousDeviceError if there's more than one, NoPairedDeviceError if
    there are none)."""
    devices = await list_devices()
    if phone_number is None:
        if len(devices) == 1:
            return devices[0]
        if not devices:
            raise NoPairedDeviceError()
        raise AmbiguousDeviceError(devices)
    for device in devices:
        sim = next((s for s in device.get("sims") or [] if _same_number(s.get("number"), phone_number)), None)
        if sim is not None:
            return {**device, "sim": sim}
    for device in devices:
        if _same_number(device.get("phoneNumber"), phone_number):
            return device
    raise UnknownDeviceError(phone_number, devices)


# --- local operations journal (explicit instruction, 2026-09-10: LOCAL file,
#     not Camerlengo -- Caroline's own bookkeeping about her own in-flight
#     operations, not part of the phone-facing protocol) ---------------------

def _journal_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "companion-operations.json"


def _load_journal(workspace_dir: str) -> dict[str, dict[str, Any]]:
    path = _journal_path(workspace_dir)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log_event("plugin:companion", "load_journal_failed", error=str(exc))
        return {}


def _save_journal(workspace_dir: str, journal: dict[str, dict[str, Any]]) -> None:
    try:
        _journal_path(workspace_dir).write_text(json.dumps(journal, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        log_event("plugin:companion", "save_journal_failed", error=str(exc))


def _journal_upsert(workspace_dir: str, op_id: str, **fields: Any) -> None:
    journal = _load_journal(workspace_dir)
    entry = journal.get(op_id, {})
    entry.update(fields)
    journal[op_id] = entry
    _save_journal(workspace_dir, journal)


def _journal_remove(workspace_dir: str, op_id: str) -> None:
    journal = _load_journal(workspace_dir)
    if journal.pop(op_id, None) is not None:
        _save_journal(workspace_dir, journal)


# --- the two-phase operation engine ------------------------------------------

async def _await_accept(request_path: str) -> None:
    """Phase 1: checks immediately, then every PHASE1_POLL_INTERVAL_S,
    forever -- no timeout, no "phone looks offline" short-circuit. Only
    ends via the caller's own task being cancelled."""
    while True:
        current = await get_mine(request_path)
        if isinstance(current, dict) and current.get("status") == "accepted":
            return
        await asyncio.sleep(PHASE1_POLL_INTERVAL_S)


async def _poll_result(result_path: str) -> Any | None:
    """One phase-2 poll. Any SwApiError here means "no result readable right
    now" -- the phone already accepted the request, so a failed poll must
    never be reported as the operation failing (that was a false positive
    seen live: an SMS that went out got reported as "failed at the result
    phase"). The error is logged, not swallowed silently, and polling keeps
    going until the phase-2 budget runs out."""
    try:
        return await get_mine(result_path)
    except SwApiError as exc:
        log_event("plugin:companion", "result_poll_error_retrying", path=result_path, error=str(exc))
        return None


async def _await_result(result_path: str, ack_at: float, report_progress: ReportProgress) -> Any:
    """Phase 2: checks immediately, then follows the 20/40/60.. backoff,
    capped at PHASE2_BUDGET_S counted from `ack_at` (NOT from when this
    coroutine started -- resuming after a restart must not reset the
    clock)."""
    deadline = ack_at + PHASE2_BUDGET_S
    value = await _poll_result(result_path)
    if value is not None:
        return value
    for delay in _phase2_backoff_delays():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(delay, remaining))
        value = await _poll_result(result_path)
        if value is not None:
            return value
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            break
        if report_progress is not None:
            report_progress(f"phone accepted, waiting on the result (~{remaining}s left)")
    raise PhoneUnreachableError(
        f"The phone accepted this request but didn't finish it within {int(PHASE2_BUDGET_S)}s of accepting -- "
        "nothing further was delivered."
    )


async def run_operation(
    workspace_dir: str, tab_id: str, request_path: str, result_path: str,
    request_payload: dict[str, Any] | None, label: str,
    report_progress: ReportProgress = None, op_id: str | None = None,
) -> Any:
    """Runs one full two-phase operation. `op_id` + `request_payload=None`
    means RESUME an already-journaled, already-written operation (used by
    resume_companion_operations after a restart) -- otherwise this starts
    a brand new one (writes the request, journals it fresh).

    On cancellation (asyncio.CancelledError, from REGISTRY.cancel_for_tab):
    deletes both Camerlengo paths so the phone doesn't act on it or write a
    result into the void, clears the journal entry, and re-raises the bare
    CancelledError (not a substitute exception) so REGISTRY still records
    this operation as "cancelled", not "error"."""
    op_id = op_id or uuid.uuid4().hex
    is_resume = request_payload is None
    try:
        if not is_resume:
            await set_mine(request_path, {**request_payload, "ts": int(time.time() * 1000)})
            _journal_upsert(
                workspace_dir, op_id, tab_id=tab_id, label=label,
                request_path=request_path, result_path=result_path,
                phase="awaiting_accept", created_at=time.time(),
            )
            log_event("plugin:companion", "operation_started", op_id=op_id, label=label)

        journal = _load_journal(workspace_dir)
        entry = journal.get(op_id, {})
        ack_at = entry.get("ack_at")

        if entry.get("phase") != "awaiting_result":
            await _await_accept(request_path)
            ack_at = time.time()
            _journal_upsert(workspace_dir, op_id, phase="awaiting_result", ack_at=ack_at)
            log_event("plugin:companion", "operation_accepted", op_id=op_id)

        assert ack_at is not None
        result = await _await_result(result_path, ack_at, report_progress)
        log_event("plugin:companion", "operation_resolved", op_id=op_id)
        return result
    except asyncio.CancelledError:
        # Re-raise the bare CancelledError (not a substitute exception) so
        # app/operations.py's REGISTRY still records this operation as
        # "cancelled", not "error" -- cleanup runs here regardless of what
        # eventually observes it (a live REGISTRY.cancel_for_tab(), or
        # nothing at all for a resumed background task, which isn't
        # currently tracked in REGISTRY -- see resume_companion_operations'
        # own docstring for that known gap).
        log_event("plugin:companion", "operation_cancelled", op_id=op_id)
        await _safe_delete(request_path)
        await _safe_delete(result_path)
        _journal_remove(workspace_dir, op_id)
        raise
    except PhoneUnreachableError:
        await _safe_delete(request_path)
        await _safe_delete(result_path)
        _journal_remove(workspace_dir, op_id)
        raise
    except Exception as exc:
        log_event(
            "plugin:companion", "operation_failed", op_id=op_id, error_type=type(exc).__name__, error=str(exc),
            traceback=traceback.format_exc(),
        )
        await _safe_delete(request_path)
        await _safe_delete(result_path)
        _journal_remove(workspace_dir, op_id)
        raise


async def _finish_and_cleanup(workspace_dir: str, op_id: str, request_path: str, result_path: str) -> None:
    await _safe_delete(request_path)
    await _safe_delete(result_path)
    _journal_remove(workspace_dir, op_id)


# --- model-facing operation constructors -------------------------------------

SMS_DUPLICATE_WINDOW_S = 600.0


def _recent_sends_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "companion-sms-recent-sends.json"


def _load_recent_sends(workspace_dir: str) -> list[dict[str, Any]]:
    try:
        return json.loads(_recent_sends_path(workspace_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save_recent_sends(workspace_dir: str, entries: list[dict[str, Any]]) -> None:
    _recent_sends_path(workspace_dir).write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def find_recent_duplicate_send(workspace_dir: str, to: str, text: str) -> dict[str, Any] | None:
    """A SMS with the same recipient and text, requested within the window and
    not already reported by the phone as a genuine failure -- including one
    whose result we never managed to read (status "pending"), since the phone
    may well have sent it anyway."""
    cutoff = time.time() - SMS_DUPLICATE_WINDOW_S
    for entry in reversed(_load_recent_sends(workspace_dir)):
        if entry.get("ts", 0) < cutoff:
            continue
        if entry.get("to") == to and entry.get("text") == text and entry.get("status") != "failed":
            return entry
    return None


def _record_send(workspace_dir: str, op_id: str, to: str, text: str) -> None:
    entries = [e for e in _load_recent_sends(workspace_dir) if e.get("ts", 0) >= time.time() - SMS_DUPLICATE_WINDOW_S]
    entries.append({"opId": op_id, "to": to, "text": text, "ts": time.time(), "status": "pending"})
    _save_recent_sends(workspace_dir, entries)


def _mark_send(workspace_dir: str, op_id: str, status: str) -> None:
    entries = _load_recent_sends(workspace_dir)
    for e in entries:
        if e.get("opId") == op_id:
            e["status"] = status
    _save_recent_sends(workspace_dir, entries)


async def send_sms(
    workspace_dir: str, tab_id: str, device_id: str, to: str, text: str, report_progress: ReportProgress,
    sub_id: int | None = None,
) -> dict[str, Any]:
    """`sub_id`: the SIM of the phone to send from (2026-12-17); None sends from the SIM Android uses for texts by default."""
    op_id = uuid.uuid4().hex
    if phone.is_local(workspace_dir, device_id):
        # this phone (RoCat for Android): sent here, at once, no round trip through the server
        _record_send(workspace_dir, op_id, to, text)
        result = await phone.send_sms(to, text, sub_id)
        _mark_send(workspace_dir, op_id, "sent" if result.get("ok") else "failed")
        return result
    request_path = f"devices/{device_id}/sms/outbox/{op_id}"
    result_path = f"devices/{device_id}/sms/outbox_result/{op_id}"
    _record_send(workspace_dir, op_id, to, text)
    payload: dict[str, Any] = {"to": to, "text": text}
    if sub_id is not None:
        payload["subId"] = sub_id
    result = await run_operation(
        workspace_dir, tab_id, request_path, result_path,
        payload, f"SMS to {to}", report_progress, op_id,
    )
    await _finish_and_cleanup(workspace_dir, op_id, request_path, result_path)
    ok = isinstance(result, dict) and bool(result.get("ok"))
    _mark_send(workspace_dir, op_id, "sent" if ok else "failed")
    return result if isinstance(result, dict) else {"ok": False, "error": "malformed result from phone"}


async def request_response(
    workspace_dir: str, tab_id: str, device_id: str, family: str, payload: dict[str, Any], report_progress: ReportProgress,
) -> Any:
    if phone.is_local(workspace_dir, device_id):
        return await phone.operation(family, payload.get("op"), payload)  # this phone: answered here
    op_id = uuid.uuid4().hex
    request_path = f"devices/{device_id}/{family}/requests/{op_id}"
    result_path = f"devices/{device_id}/{family}/responses/{op_id}"
    label = f"{family} {payload.get('op', 'request')}"
    result = await run_operation(workspace_dir, tab_id, request_path, result_path, payload, label, report_progress, op_id)
    await _finish_and_cleanup(workspace_dir, op_id, request_path, result_path)
    return result


async def device_or_all_request(
    workspace_dir: str, tab_id: str, family: str, from_number: Any, payload: dict[str, Any], report_progress: ReportProgress = None,
) -> Any:
    """Shared by companion_plugin.py's tool handlers AND main.py's REST
    endpoints (2026-10-04, "запрашивать все данные с телефона не из чата")
    -- the same fan-out either path needs: a named phone gets that device's
    own answer as-is; no phone named fans out to EVERY paired phone,
    sequentially (a handful of phones at most, generous no-timeout
    protocol), each result tagged with sourceNumber. report_progress is
    optional/cosmetic (feeds a mid-wait status line back to a live tool
    call) -- safely None for a REST caller with no chat turn to narrate
    into."""
    if from_number:
        device = await resolve_device(str(from_number).strip())
        return await request_response(workspace_dir, tab_id, device["deviceId"], family, payload, report_progress)
    devices = await list_devices()
    if not devices:
        raise NoPairedDeviceError()
    if len(devices) == 1:
        return await request_response(workspace_dir, tab_id, devices[0]["deviceId"], family, payload, report_progress)
    merged: list[dict[str, Any]] = []
    for device in devices:
        result = await request_response(workspace_dir, tab_id, device["deviceId"], family, payload, report_progress)
        if isinstance(result, list):
            for item in result:
                merged.append({**item, "sourceNumber": device.get("phoneNumber")} if isinstance(item, dict) else item)
    return merged


# --- leftovers of lookups nobody waits for ------------------------------------

BACKGROUND_REQUEST_LIFE_S = 600.0
LOOKUP_FAMILIES = ("contacts", "sms_query", "logs")


def _abandoned_request(payload: Any, now_ms: float) -> bool:
    """A background lookup that is over: expired, or written by a version that gave it no expiry (those are
    the only ones born "accepted"). A lookup somebody asked for has neither and waits for its phone."""
    if not isinstance(payload, dict):
        return True
    if isinstance(payload.get("expiresAt"), (int, float)):
        return payload["expiresAt"] < now_ms
    return payload.get("status") == "accepted" and set(payload) == {"op", "status"} and payload.get("op") == "list"


async def purge_abandoned_lookups(workspace_dir: str) -> int:
    """Removes abandoned lookup requests and every answer without a request, in one write per list
    (2026-12-14: 15 000 requests and 180 MB of answers kept a phone busy for good). The answers are never
    downloaded, only the few that still belong to a live request. Returns how many requests went."""
    journal = _load_journal(workspace_dir)
    removed = 0
    for device in await list_devices():
        for family in LOOKUP_FAMILIES:
            base = f"devices/{device['deviceId']}/{family}"
            requests = await get_all_mine(f"{base}/requests")
            now_ms = time.time() * 1000
            keep = {op: body for op, body in requests.items() if op in journal or not _abandoned_request(body, now_ms)}
            answers: dict[str, Any] = {}
            for op in keep:
                answer = await get_mine(f"{base}/responses/{op}")
                if answer is not None:
                    answers[op] = answer
            if len(keep) != len(requests):
                await _call("var:setAllMine", path=f"{base}/requests", value=keep)
                removed += len(requests) - len(keep)
            await _call("var:setAllMine", path=f"{base}/responses", value=answers)
            if removed:
                log_event("plugin:companion", "abandoned_lookups_purged", family=family, removed=removed)
    return removed


# --- restart-survival: resume whatever the journal says is still open -------

# Per explicit instruction (2026-09-15): exact correspondence in BOTH
# directions -- a phone-originated message can now carry real attachment
# bytes too (list of {"name", "mimeType", "dataBase64"}, same wire shape
# chat_session.py's _attachment_to_blocks already consumes), not just text.
InjectToTab = Callable[[str, str, "list[dict[str, Any]] | None"], bool]


async def resume_companion_operations(workspace_dir: str, inject_to_tab: InjectToTab) -> None:
    """Called once at backend startup. For every still-open journal entry:
    resumes waiting (from whatever phase it was in, ack time unchanged),
    and delivers the eventual outcome as a proactive message into the tab
    that started it -- there's no live tool call left to return it to."""
    journal = _load_journal(workspace_dir)
    if not journal:
        return
    log_event("plugin:companion", "resuming_operations", count=len(journal))
    for op_id, entry in list(journal.items()):
        asyncio.create_task(_resume_one(workspace_dir, op_id, entry, inject_to_tab))


async def _resume_one(workspace_dir: str, op_id: str, entry: dict[str, Any], inject_to_tab: InjectToTab) -> None:
    tab_id = entry.get("tab_id")
    label = entry.get("label", "a companion request")
    request_path = entry.get("request_path")
    result_path = entry.get("result_path")
    if not (tab_id and request_path and result_path):
        log_event("plugin:companion", "resume_entry_malformed", op_id=op_id)
        _journal_remove(workspace_dir, op_id)
        return
    try:
        result = await run_operation(workspace_dir, tab_id, request_path, result_path, None, label, None, op_id)
        await _finish_and_cleanup(workspace_dir, op_id, request_path, result_path)
        inject_to_tab(
            tab_id,
            f"[The '{label}' request you started before Caroline's backend last restarted has now completed. "
            f"Result: {result}]",
        )
    except asyncio.CancelledError:
        pass  # already cleaned up inside run_operation; nothing to tell the user
    except Exception as exc:  # noqa: BLE001
        inject_to_tab(
            tab_id,
            f"[The '{label}' request you started before Caroline's backend last restarted did not complete: {exc}]",
        )


# --- engine-level tab wiring (started from main.py, next to the scheduler
#     due-check loop -- see companion_plugin.py's docstring) -------------------

HistorySnapshot = Callable[[str], "list[dict[str, Any]] | None"]
GetActiveTabIds = Callable[[], list[str]]
# Per-tab lamp/status-bar source, matching chat_session.py's own
# _compute_public_status() exactly: {"state": "ready"|"working"|
# "recovering"|"error", "reason": str}. None if that tab has no live
# session right now (e.g. between a companion inbox drain and the tab
# actually starting up) -- nothing gets published for it that tick.
TabStatusSnapshot = Callable[[str], dict[str, str] | None]
# Each named tab's mode, available modes and lamp state ({"mode", "available", "state", "reason"}), for machines/<id>/info.
TabDetails = Callable[["list[str]"], Awaitable["dict[str, dict[str, Any]]"]]
# A command from another device to one of this machine's tabs ({"op": "mode" | "rename" | "clear" | "close", ...}). True
# when it is done with (applied or refused for good), False to try it again on the next tick.
TabCommand = Callable[[str, "dict[str, Any]"], Awaitable[bool]]


def _history_cursor_path(workspace_dir: str) -> Path:
    # -v3: the history moved to machines/<id>/tabs/<tab>/ (2026-12-27), so every tab is sent there once again
    return Path(workspace_dir) / "companion-history-cursor-v3.json"


def _load_history_cursor(workspace_dir: str) -> dict[str, Any]:
    """Per-tab count of how many history entries have already been pushed
    to the phone -- lets the sync send only NEW entries each tick instead
    of re-transferring the whole transcript. Mirrors
    ratatosk_channel.py's own cursor-file pattern."""
    path = _history_cursor_path(workspace_dir)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log_event("plugin:companion", "load_history_cursor_failed", error=str(exc))
        return {}


def _save_history_cursor(workspace_dir: str, cursors: dict[str, Any]) -> None:
    try:
        _history_cursor_path(workspace_dir).write_text(json.dumps(cursors, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        log_event("plugin:companion", "save_history_cursor_failed", error=str(exc))


# Per explicit instruction (2026-09-15): "точное соответствие... в обе
# стороны" -- the phone must show real attachment/image content, not just
# a filename (there's no channel for it to fetch the file separately; the
# only wire is this same var:* JSON store). A cap still exists because a
# single pathological attachment (a multi-hundred-MB video, say) synced
# into a JSON KV value would be a real problem for both the phone's JSON
# parser and Camerlengo's storage, not because ordinary photos/documents
# need one -- 20MB comfortably covers any real photo or PDF a phone would
# actually be shown.
MAX_EMBEDDED_ATTACHMENT_BYTES = 20 * 1024 * 1024


_ATT_ID_OK = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")


def _attachment_dir(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / "companion-att" / tab_id


def _history_state(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict) and isinstance(raw.get("hash"), str):
        return {"hash": raw["hash"], "uploaded": list(raw.get("uploaded") or [])}
    return {"hash": "", "uploaded": []}  # anything older (positional cursors) = never synced


async def _sync_history(workspace_dir: str, get_active_tab_ids: GetActiveTabIds, history_snapshot: HistorySnapshot) -> None:
    """Mirrors what each tab's desktop chat window SHOWS to the phone, as one
    value per tab (tabs/<id>/history_v2 = {"v": 2, "entries": [...]}) plus one
    key per attachment (tabs/<id>/att/<attId>, written once). One value per
    tab, not one key per message: every Camerlengo write costs ~1s, so a
    200-message window written key by key took minutes (confirmed live),
    while one value takes seconds regardless of window size. Only rewritten
    when the visible content actually changed."""
    from app import remote_tabs
    from app.machine import machine_id
    me = machine_id(workspace_dir)
    try:
        cursors = _load_history_cursor(workspace_dir)
        for tab_id in get_active_tab_ids():
            entries = history_snapshot(tab_id)
            if entries is None:
                continue  # the desktop hasn't reported what it shows for this tab yet
            state = _history_state(cursors.get(tab_id))
            digest = hashlib.sha1(json.dumps(entries, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            if digest == state["hash"]:
                continue
            uploaded = set(state["uploaded"])
            wire_entries: list[dict[str, Any]] = []
            for entry in entries:
                wire_atts = []
                for att in entry.get("attachments") or []:
                    if not isinstance(att, dict):
                        continue
                    wire: dict[str, Any] = {"name": att.get("name", "attachment"), "mimeType": att.get("mimeType")}
                    att_id = att.get("attId")
                    if att.get("tooLarge"):
                        wire["tooLarge"] = True
                    elif isinstance(att_id, str) and _ATT_ID_OK.match(att_id):
                        if att_id not in uploaded:
                            saved = _attachment_dir(workspace_dir, tab_id) / f"{att_id}.json"
                            if saved.exists():
                                await set_mine(remote_tabs.tab_key(me, tab_id, f"att/{att_id}"), json.loads(saved.read_text(encoding="utf-8")))
                                uploaded.add(att_id)
                        if att_id in uploaded:
                            wire["attId"] = att_id
                    wire_atts.append(wire)
                wire_entries.append({"role": entry.get("role"), "text": entry.get("text", ""), "ts": entry.get("ts"), "attachments": wire_atts})
            await set_mine(remote_tabs.tab_key(me, tab_id, "history_v2"), {"v": 2, "entries": wire_entries})
            cursors[tab_id] = {"hash": digest, "uploaded": sorted(uploaded)}
            _save_history_cursor(workspace_dir, cursors)  # per tab: a later tab failing must not redo this one
            log_event("plugin:companion", "history_synced", tab_id=tab_id, total=len(wire_entries), attachments=len(uploaded))
    except Exception as exc:  # noqa: BLE001 -- best effort, never break the loop
        log_event("plugin:companion", "history_sync_failed", error=str(exc))


# The lamp/status-bar state of each tab (chat_session.py's _compute_public_status(), the SAME state the desktop's own
# {type:"status"} drives; explicit instruction 2026-09-15: the phone shows exactly what the desktop shows) is part of
# machines/<id>/info since 2026-12-27 (_sync_machine_info): written when it changes, not every tick per tab.


# --- tabs_list: desired-state publishing (explicit instruction, 2026-09-26) --
# The desktop (WPF) sends its tab list only when tabs are added/closed/renamed
# (and at startup). Publishing it to Camerlengo used to happen inline in that
# one request, best-effort -- if SquirrelWisdom was down or not yet logged in
# at that moment (confirmed: 502s on user:verify), the phone's tab bar stayed
# empty ("No Tabs Yet") until the next tab change, because nothing retried.
# Now the request only records the DESIRED list (persisted, so a backend
# restart before the desktop resends still has it) and the inbox loop
# reconciles it: published on the next tick once SW is reachable, retried
# every tick while it fails, and refreshed every TAB_LIST_REFRESH_S so an
# account switch or a wiped remote value also heals on its own.
TAB_LIST_REFRESH_S = 300.0

_tab_list_desired: "list[Any] | None" = None
_tab_list_published_at: float | None = None  # monotonic; None = desired list not yet published
_tab_list_listeners: "list[Callable[[], None]]" = []


def _tab_list_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "companion-tab-list.json"


def _clean_tab_list(tabs: Any) -> "list[dict[str, str]]":
    out: list[dict[str, str]] = []
    for t in tabs if isinstance(tabs, list) else []:
        if isinstance(t, dict) and str(t.get("id", "")).isdigit() and all(o["id"] != str(t["id"]) for o in out):
            out.append({"id": str(t["id"]), "name": str(t.get("name") or f"Tab {t['id']}")})
    return out


def on_tab_list_change(listener: "Callable[[], None]") -> None:
    """Called after the tab list changed from here (a rename or a close from another device): the window adopts it."""
    _tab_list_listeners.append(listener)


def _tab_list_seq_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "companion-tab-list-seq.json"


def tab_list_seq(workspace_dir: str) -> int:
    """The number of the window's latest change of the list this backend has (the window counts its changes): a list the
    window gets back with a smaller number was made before its latest change and is not taken."""
    try:
        return int(json.loads(_tab_list_seq_path(workspace_dir).read_text(encoding="utf-8")).get("seq") or 0)
    except Exception:  # noqa: BLE001 -- none yet
        return 0


def request_tab_list_publish(workspace_dir: str, tabs: "list[Any]", seq: "int | None" = None) -> None:
    """Records the desktop's current tab list as the desired remote state.
    Never talks to the network itself -- _sync_machine_info does that."""
    global _tab_list_desired, _tab_list_published_at
    if isinstance(seq, int) and seq > tab_list_seq(workspace_dir):
        try:
            _tab_list_seq_path(workspace_dir).write_text(json.dumps({"seq": seq}) + "\n", encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            log_event("plugin:companion", "tab_list_seq_persist_failed", error=str(exc))
    if tabs == _tab_list_desired:
        return  # unchanged resend; keep the existing published/refresh state
    _tab_list_desired = tabs
    _tab_list_published_at = None
    try:
        _tab_list_path(workspace_dir).write_text(json.dumps(tabs, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 -- persistence is a bonus, never fail the request
        log_event("plugin:companion", "tab_list_persist_failed", error=str(exc))


def current_tab_list(workspace_dir: str) -> "list[dict[str, str]]":
    """This machine's chat tabs as its window last said, or as changed from another device since."""
    global _tab_list_desired
    from_settings = _desktop_settings_tab_list()
    if from_settings is not None:
        return from_settings
    if _tab_list_desired is None:
        try:
            _tab_list_desired = json.loads(_tab_list_path(workspace_dir).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 -- no file or an unreadable one: no tabs known yet
            return []
    return _clean_tab_list(_tab_list_desired)


def _changed_from_here(workspace_dir: str, tabs: "list[dict[str, str]]") -> None:
    request_tab_list_publish(workspace_dir, tabs)
    for listener in list(_tab_list_listeners):
        try:
            listener()
        except Exception as exc:  # noqa: BLE001 -- a listener must never break the change
            log_event("plugin:companion", "tab_list_listener_failed", error=str(exc)[:200])


def rename_tab(workspace_dir: str, tab_id: str, name: str) -> bool:
    tabs = current_tab_list(workspace_dir)
    name = name.strip()[:80]
    if not name or not any(t["id"] == tab_id for t in tabs):
        return False
    _changed_from_here(workspace_dir, [{**t, "name": name} if t["id"] == tab_id else t for t in tabs])
    return True


def remove_tab(workspace_dir: str, tab_id: str) -> bool:
    """Takes a closed tab out of the list. The last tab stays: a machine always has one."""
    tabs = current_tab_list(workspace_dir)
    if len(tabs) <= 1 or not any(t["id"] == tab_id for t in tabs):
        return False
    _changed_from_here(workspace_dir, [t for t in tabs if t["id"] != tab_id])
    return True


def _visible_transcript_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"companion-visible-{tab_id}.json"


def save_visible_transcript(workspace_dir: str, tab_id: str, entries: "list[Any]") -> None:
    """Stores what the desktop chat window says it is SHOWING for this tab
    (chat.js's visible_transcript_set) -- the single source the phone
    mirrors (explicit instruction, 2026-09-26: what the desktop doesn't
    show must not be synced)."""
    try:
        clean = []
        att_dir = _attachment_dir(workspace_dir, tab_id)
        for e in entries:
            if not (isinstance(e, dict) and e.get("role") in ("user", "assistant")):
                continue
            light_atts = []
            for att in e.get("attachments") or []:
                if not isinstance(att, dict):
                    continue
                att_id = att.get("attId")
                data = att.get("dataBase64")
                if isinstance(att_id, str) and _ATT_ID_OK.match(att_id) and isinstance(data, str) and data:
                    target = att_dir / f"{att_id}.json"
                    if not target.exists():
                        att_dir.mkdir(parents=True, exist_ok=True)
                        target.write_text(json.dumps({"name": att.get("name"), "mimeType": att.get("mimeType"), "dataBase64": data}), encoding="utf-8")
                light_atts.append({k: att.get(k) for k in ("name", "mimeType", "attId", "tooLarge") if att.get(k) is not None})
            clean.append({**{k: v for k, v in e.items() if k != "attachments"}, "attachments": light_atts})
        path = _visible_transcript_path(workspace_dir, tab_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")
        if path.exists():
            # 2026-10-30: the version being replaced stays as .prev.json -- a window that lost entries must not
            # leave this file as the only copy (the full record is app/transcript_journal.py's journal)
            shutil.copyfile(path, path.with_suffix(".prev.json"))
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001
        log_event("plugin:companion", "visible_transcript_save_failed", tab_id=tab_id, error=str(exc))


def load_visible_transcript(workspace_dir: str, tab_id: str) -> "list[dict[str, Any]] | None":
    """None until the desktop window has reported once for this tab -- the
    caller must then skip syncing that tab rather than mirror a guess."""
    path = _visible_transcript_path(workspace_dir, tab_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log_event("plugin:companion", "visible_transcript_load_failed", tab_id=tab_id, error=str(exc))
        return None
    return data if isinstance(data, list) else None


def _desktop_settings_tab_list() -> "list[dict[str, str]] | None":
    """The desktop app's own open tabs, read from its settings.json
    (AppSettings.OpenTabIds/TabNames under %APPDATA%/Caroline). The WPF
    window only pushes tab_list_set on add/close/rename, so a tab list
    missed while SW was down would never be re-sent; the file is always
    current."""
    import os
    from app.workspace_dir import hosted
    appdata = None if hosted() else os.environ.get("APPDATA")       # hosted: never the standalone app's settings
    if not appdata:
        return None
    try:
        data = json.loads((Path(appdata) / "Caroline" / "settings.json").read_text(encoding="utf-8"))
        ids = data.get("OpenTabIds")
        names = data.get("TabNames") or {}
        if not isinstance(ids, list) or not ids:
            return None
        return [{"id": str(i), "name": str(names.get(str(i)) or f"Tab {i}")} for i in ids]
    except Exception:  # noqa: BLE001 -- best effort, the WS op path still works
        return None


# What this machine last published as machines/<id>/info, without "seen": rewritten when it changes (a tab, a name, a mode,
# a lamp) and every TAB_LIST_REFRESH_S anyway, so the other devices see the machine is there.
_info_published: "dict[str, Any] | None" = None


def machine_info(workspace_dir: str, tab_details: "dict[str, dict[str, Any]]") -> "dict[str, Any]":
    """machines/<id>/info without its "seen": the machine's name and each tab with its name, mode, available modes and lamp
    state (app/remote_tabs.py)."""
    from app.machine import host
    tabs = []
    for t in current_tab_list(workspace_dir):
        d = tab_details.get(t["id"]) or {}
        tabs.append({"id": t["id"], "name": t["name"], "mode": d.get("mode") or "claude", "available": d.get("available") or {},
                     "state": d.get("state") or "ready", "reason": d.get("reason") or ""})
    return {"host": host(workspace_dir), "tabs": tabs}


async def _sync_machine_info(workspace_dir: str, tab_details: "TabDetails") -> None:
    global _info_published, _tab_list_published_at
    from app import remote_tabs
    from app.machine import machine_id
    try:
        ids = [t["id"] for t in current_tab_list(workspace_dir)]
        info = machine_info(workspace_dir, await tab_details(ids))
        due = _tab_list_published_at is None or time.monotonic() - _tab_list_published_at >= TAB_LIST_REFRESH_S
        if info == _info_published and not due:
            return
        await set_mine(remote_tabs.info_key(machine_id(workspace_dir)), {**info, "seen": remote_tabs.now_ms()})
    except Exception as exc:  # noqa: BLE001 -- retried on the next tick
        log_event("plugin:companion", "machine_info_sync_failed", error=str(exc))
        return
    if _info_published is None or info["tabs"] != _info_published.get("tabs"):
        log_event("plugin:companion", "machine_info_published", tabs=len(info["tabs"]))
    _info_published = info
    _tab_list_published_at = time.monotonic()


_LEGACY_DONE = "companion-legacy-keys-removed.json"
_LEGACY_PROGRESS = "companion-legacy-keys-progress.json"   # the old tabs already cleaned, so a stopped run goes on from there
_legacy_task: "asyncio.Task[None] | None" = None


def _legacy_done_tabs(workspace_dir: str) -> set[str]:
    try:
        return set(json.loads((Path(workspace_dir) / _LEGACY_PROGRESS).read_text(encoding="utf-8")).get("done") or [])
    except (OSError, ValueError, AttributeError, TypeError):
        return set()


async def _remove_legacy_keys(workspace_dir: str) -> bool:
    """Once per installation: the account-wide tabs_list and tabs/<id>/... of before machines/<id>/ (2026-12-27) go, so no
    device shows two machines' tabs mixed under one number. An account that had many tabs takes minutes (369 on the test
    account, 2026-12-30): each cleaned tab is kept in _LEGACY_PROGRESS, and a run that stops (an error, the program closed)
    goes on from there. Returns whether it is done."""
    marker = Path(workspace_dir) / _LEGACY_DONE
    if marker.exists():
        return True
    progress = Path(workspace_dir) / _LEGACY_PROGRESS
    done = _legacy_done_tabs(workspace_dir)
    try:
        for tab_id in await list_mine("tabs"):
            if tab_id in done:
                continue
            for att_id in (await get_all_mine(f"tabs/{tab_id}/att")).keys():
                await _safe_delete(f"tabs/{tab_id}/att/{att_id}")
            for msg_id in (await get_all_mine(f"tabs/{tab_id}/inbox")).keys():
                await _safe_delete(f"tabs/{tab_id}/inbox/{msg_id}")
            for leaf in (await get_all_mine(f"tabs/{tab_id}")).keys():
                await _safe_delete(f"tabs/{tab_id}/{leaf}")
            done.add(tab_id)
            progress.write_text(json.dumps({"done": sorted(done)}) + "\n", encoding="utf-8")
        if (await get_mine("tabs_list")) is not None:
            await _safe_delete("tabs_list")
    except Exception as exc:  # noqa: BLE001 -- goes on from the last cleaned tab
        log_event("plugin:companion", "legacy_keys_remove_failed", error=(str(exc) or type(exc).__name__)[:300], done=len(done))
        return False
    marker.write_text(json.dumps({"at": int(time.time() * 1000)}) + "\n", encoding="utf-8")
    progress.unlink(missing_ok=True)
    log_event("plugin:companion", "legacy_keys_removed", tabs=len(done))
    return True


def _start_legacy_cleanup(workspace_dir: str) -> None:
    """The cleanup runs beside the inbox loop, never in its tick: messages to the tabs, this machine's info and the history
    go on while it works (2026-12-30: it held them all for 14 minutes)."""
    global _legacy_task
    if (Path(workspace_dir) / _LEGACY_DONE).exists() or (_legacy_task is not None and not _legacy_task.done()):
        return

    async def _run() -> None:
        while not await _remove_legacy_keys(workspace_dir):
            await asyncio.sleep(INBOX_LOOP_INTERVAL_S)

    _legacy_task = supervise("companion_legacy_cleanup", _run)


# Message ids already injected into a live tab during this process's lifetime.
# A delete that hasn't yet shown up in the next inbox read used to let the
# same phone message be injected again -- confirmed live as two identical
# deliveries about a second apart. Bounded: only ids still present in a
# read are ever relevant, so the set is pruned to what the latest read saw.
_injected_inbox_msg_ids: set[str] = set()


async def _drain_inbox(workspace_dir: str, inject_to_tab: InjectToTab, tab_ids: "list[str]", stop_tab: "Callable[[str], None]",
                       tab_command: "TabCommand | None" = None) -> bool:
    """False when the server could not be reached at all; the caller skips the rest of its tick."""
    # One read per tab's own inbox. Reading the whole `tabs` subtree in one
    # call stopped working once tabs/<id>/history_v2 and tabs/<id>/att/* got
    # big (Camerlengo answers "nothing" for it -- confirmed live: phone
    # messages sat unread in Camerlengo and never reached the desktop).
    from app import remote_tabs
    from app.machine import machine_id
    me = machine_id(workspace_dir)
    for index, tab_id in enumerate(tab_ids):
        inbox_path = remote_tabs.tab_key(me, tab_id, "inbox")
        try:
            inbox = await get_all_mine(inbox_path)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # No connection at all (2026-11-20..22 live, "getaddrinfo failed" while offline): every tab's
            # read and then every sync of the tick failed the same way, each after its 3 attempts -- 252
            # inbox_read_failed in two days, up to 21 a minute. An HTTP error (502/504) still goes per tab,
            # and so does a read that timed out once connected (a big inbox): the server is there.
            log_event("plugin:companion", "inbox_read_failed", tab_id=tab_id, error=str(exc) or type(exc).__name__,
                      server_unreachable=True, skipped_tabs=len(tab_ids) - index - 1)
            return False
        except Exception as exc:  # noqa: BLE001
            log_event("plugin:companion", "inbox_read_failed", tab_id=tab_id, error=str(exc))
            continue
        if not isinstance(inbox, dict):
            continue
        _injected_inbox_msg_ids.intersection_update(inbox.keys())
        if not inbox:
            continue
        # In the order the phone sent them: a Stop drops what was sent before it and keeps what came after.
        for msg_id, msg in sorted(inbox.items(), key=lambda kv: (kv[1].get("ts") or 0) if isinstance(kv[1], dict) else 0):
            if msg_id in _injected_inbox_msg_ids:
                await _safe_delete(f"{inbox_path}/{msg_id}")
                continue
            if isinstance(msg, dict) and msg.get("stop") is True:  # the phone's Stop button
                try:
                    stop_tab(tab_id)
                except Exception as exc:  # noqa: BLE001 -- left in the inbox, retried next tick
                    log_event("plugin:companion", "inbox_stop_failed", tab_id=tab_id, msg_id=msg_id, error=str(exc))
                    continue
                _injected_inbox_msg_ids.add(msg_id)
                await _safe_delete(f"{inbox_path}/{msg_id}")
                log_event("plugin:companion", "inbox_stop_applied", tab_id=tab_id, msg_id=msg_id)
                continue
            if isinstance(msg, dict) and msg.get("op"):  # a command from another device: mode, rename, clear, close
                try:
                    done = tab_command is not None and await tab_command(tab_id, msg)
                except Exception as exc:  # noqa: BLE001 -- left in the inbox, retried next tick
                    log_event("plugin:companion", "inbox_command_failed", tab_id=tab_id, msg_id=msg_id, error=str(exc)[:300])
                    continue
                if done:
                    _injected_inbox_msg_ids.add(msg_id)
                    await _safe_delete(f"{inbox_path}/{msg_id}")
                    log_event("plugin:companion", "inbox_command_applied", tab_id=tab_id, msg_id=msg_id, op=str(msg.get("op")))
                continue
            text = msg.get("text") if isinstance(msg, dict) else None
            raw_attachments = msg.get("attachments") if isinstance(msg, dict) else None
            attachments = raw_attachments if isinstance(raw_attachments, list) and raw_attachments else None
            has_text = isinstance(text, str) and bool(text.strip())
            if not has_text and not attachments:
                await _safe_delete(f"{inbox_path}/{msg_id}")
                continue
            try:
                delivered = inject_to_tab(tab_id, text if has_text else "", attachments)
            except Exception as exc:  # noqa: BLE001
                log_event("plugin:companion", "inbox_inject_failed", tab_id=tab_id, msg_id=msg_id, error=str(exc))
                delivered = False
            if delivered:
                _injected_inbox_msg_ids.add(msg_id)
                await _safe_delete(f"{inbox_path}/{msg_id}")
                log_event("plugin:companion", "inbox_message_injected", tab_id=tab_id, msg_id=msg_id)
    return True


async def _inbox_loop_tick(
    workspace_dir: str, get_active_tab_ids: GetActiveTabIds, inject_to_tab: InjectToTab, history_snapshot: HistorySnapshot,
    tab_details: TabDetails, stop_tab: "Callable[[str], None]", tab_command: "TabCommand | None" = None,
) -> None:
    if not is_logged_in():
        return  # not paired to any SW account yet -- nothing to sync
    _start_legacy_cleanup(workspace_dir)
    # Other devices -> this machine first: a message the user just sent must not wait
    # behind the (slower) machine -> devices syncs.
    tab_ids = list(dict.fromkeys(list(get_active_tab_ids()) + [t["id"] for t in current_tab_list(workspace_dir)]))
    if not await _drain_inbox(workspace_dir, inject_to_tab, tab_ids, stop_tab, tab_command):
        return  # the server is unreachable: the syncs below would fail the same way; the next tick tries again
    await _sync_machine_info(workspace_dir, tab_details)
    await _sync_history(workspace_dir, get_active_tab_ids, history_snapshot)


def start_companion_inbox_loop(
    workspace_dir: str, get_active_tab_ids: GetActiveTabIds, inject_to_tab: InjectToTab, history_snapshot: HistorySnapshot,
    tab_details: TabDetails, stop_tab: "Callable[[str], None]", tab_command: "TabCommand | None" = None,
    interval_s: float = INBOX_LOOP_INTERVAL_S,
) -> "asyncio.Task[None]":
    """Started once from main.py's startup hook (needs a running loop),
    same shape as scheduler_plugin.start_due_check_loop and
    ratatosk_channel.start_ratatosk_owner_channel."""
    log_event("plugin:companion", "inbox_loop_starting", interval_s=interval_s)

    async def _loop() -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await _inbox_loop_tick(
                    workspace_dir, get_active_tab_ids, inject_to_tab, history_snapshot,
                    tab_details, stop_tab, tab_command,
                )
            except Exception as exc:  # noqa: BLE001 -- a bad tick must never kill the loop
                log_event("plugin:companion", "inbox_loop_tick_failed", error=str(exc))

    return supervise("companion_inbox", _loop)


# --- SMS local-copy sync loop -------------------------------------------------

async def _sms_sync_tick(workspace_dir: str) -> None:
    """One attempt PER paired device: ask that phone for everything since
    the last successful sync of ITS OWN bucket, wait a bounded window,
    merge whatever comes back. Devices are synced one at a time
    (sequentially, not concurrently) -- simplest correct thing, and with a
    handful of phones the worst case (every phone timing out its own
    SMS_SYNC_RESPONSE_WAIT_S) is still comfortably under the default interval.
    Silent no-op (not an error) for any device that never answers -- see
    this module's own "SMS local-copy sync" header comment for why that's
    the correct, deliberate behavior here, not a failure to surface."""
    if not is_logged_in():
        return
    try:
        devices = await list_devices()
    except Exception as exc:  # noqa: BLE001 -- a bad tick must never kill the loop
        log_event("plugin:companion", "sms_sync_device_list_failed", error=str(exc))
        return
    if not devices:
        return
    # Read and written off the event loop (2026-12-23): the whole store, a megabyte and more, held the loop.
    store = await asyncio.to_thread(load_store, workspace_dir)
    changed = False
    for device in devices:
        if await _sms_sync_one_device(store, device["deviceId"], device.get("phoneNumber")):
            changed = True
    if changed:
        await save_store_async(workspace_dir, store)


async def _sms_sync_one_device(store: dict[str, Any], device_id: str, phone_number: str | None) -> bool:
    """Returns True if a response was received (and merged into `store` in
    place) -- False means the phone didn't answer in time this attempt,
    nothing to persist."""
    since = since_cursor(store, device_id)
    from app.workspace_dir import WORKSPACE_DIR  # noqa: PLC0415

    if phone.is_local(WORKSPACE_DIR, device_id):
        # this phone: read here (RocatPhoneBridge), not asked through the server
        try:
            response: Any = {"messages": await phone.dump_sms(since)}
        except Exception as exc:  # noqa: BLE001 -- no permission yet, or the bridge is down: nothing this time
            log_event("plugin:companion", "sms_sync_local_failed", error=str(exc))
            return False
        return _merge_sms_response(store, device_id, phone_number, since, response)
    request_path = f"devices/{device_id}/sms/sync_request"
    response_path = f"devices/{device_id}/sms/sync_response"
    # Clear any stale response from a PREVIOUS abandoned attempt first --
    # otherwise a late answer to an attempt we already gave up on could be
    # mistaken for the answer to THIS one (no ts/request-id correlation is
    # kept, so staleness is prevented instead by always starting clean).
    await _safe_delete(response_path)
    await set_mine(request_path, {"since": since, "ts": int(time.time() * 1000)})
    deadline = time.monotonic() + SMS_SYNC_RESPONSE_WAIT_S
    response: Any = None
    while time.monotonic() < deadline:
        response = await get_mine(response_path)
        if response is not None:
            break
        await asyncio.sleep(SMS_SYNC_POLL_INTERVAL_S)
    await _safe_delete(request_path)
    await _safe_delete(response_path)
    if response is None:
        log_event("plugin:companion", "sms_sync_no_response", device_id=device_id, since=since)
        return False
    return _merge_sms_response(store, device_id, phone_number, since, response)


def _merge_sms_response(store: dict[str, Any], device_id: str, phone_number: str | None, since: Any, response: Any) -> bool:
    messages = response.get("messages") if isinstance(response, dict) else None
    if not isinstance(messages, list):
        log_event("plugin:companion", "sms_sync_malformed_response", device_id=device_id)
        return False
    fresh: list[dict[str, Any]] = []
    added = merge_messages(store, device_id, phone_number, messages, fresh)
    log_event("plugin:companion", "sms_sync_ok", device_id=device_id, received=len(messages), added=added)
    # A text that came to the owner's phone is a message like any other (2026-12-02: the sync kept a copy and told
    # nobody, so even the answer to a text sent at the owner's request went unseen). Not on the first sync of a
    # device, which brings its whole history.
    if since is not None and _on_new_sms is not None:
        for msg in fresh:
            if str(msg.get("type")) in SMS_TYPES_INBOX and str(msg.get("body") or "").strip():
                _on_new_sms(sms_note(device_id, phone_number, msg))
    return True


# A received text: the companion app and RoCat's phone bridge both send "inbox" (SmsRepository.readRows); "1" is
# Telephony.Sms.MESSAGE_TYPE_INBOX itself, for a phone that sends the raw column.
SMS_TYPES_INBOX = ("inbox", "1")
_on_new_sms: Callable[[str], None] | None = None


def sms_note(device_id: str, phone_number: str | None, msg: dict[str, Any]) -> str:
    """The note about one received text: the same shape as a messenger's, so app/notification_policy.route handles it
    (the owner's own correspondence: told only when he asked for it)."""
    from app.notification_policy import OWNER_CORRESPONDENCE_RULE
    from app.untrusted_text import third_party_label, third_party_text

    address = str(msg.get("address") or "unknown")
    digits = "".join(ch for ch in address if ch.isdigit())
    when = ""
    try:
        when = f", at {datetime.fromtimestamp(msg['date'] / 1000).astimezone().strftime('%Y-%m-%d %H:%M')}"
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        pass   # a date the phone did not give, or one the platform cannot convert: the note goes without it
    name = third_party_label(address)
    # The number of the SIM it came to (2026-12-17: two SIMs in one phone): the answer goes from that one.
    to_number = msg.get("simNumber") or phone_number
    from_arg = f', fromNumber="{to_number}"' if to_number else ""
    return (
        f'[New SMS message in the owner\'s phone{f" ({to_number})" if to_number else ""}, from "{name}" '
        f'(address={name}, digits={digits}, thread={device_id}:{msg.get("threadId")}{when}, account="owner"):\n'
        f'{third_party_text(str(msg.get("body") or ""), name)}\n'
        f'{OWNER_CORRESPONDENCE_RULE} (companion_sms_send(to="{address}"{from_arg}, text=...)).]'
    )


def start_sms_sync_loop(workspace_dir: str,
                        on_new_sms: Callable[[str], None] | None = None) -> "asyncio.Task[None]":
    """`on_new_sms` receives the note about every text the owner's phone received since the last sync (2026-12-02).
    Started once from main.py's startup hook, independent of
    start_companion_inbox_loop -- a stalled/slow sync attempt (bounded at
    SMS_SYNC_RESPONSE_WAIT_S, but still real wall-clock time) must never
    delay that loop's own 3s history/status/inbox cadence."""
    global _on_new_sms
    _on_new_sms = on_new_sms
    log_event("plugin:companion", "sms_sync_loop_starting")

    async def _loop() -> None:
        from app import owner_settings
        while True:
            await asyncio.sleep(float(owner_settings.get(workspace_dir, "sms.check_every_minutes")) * 60)
            try:
                await _sms_sync_tick(workspace_dir)
            except Exception as exc:  # noqa: BLE001 -- a bad tick must never kill the loop
                log_event("plugin:companion", "sms_sync_tick_failed", error=str(exc))

    return supervise("companion_sms_sync", _loop)


# --- Contacts local-copy sync loop --------------------------------------------
#
# Per explicit instruction (2026-10-07): mirrors the SMS sync loop above --
# same "a phone isn't reliably reachable live" reasoning, same cadence.
# Deliberately reuses the EXISTING generic devices/<id>/contacts/requests/
# {opId} -> responses/{opId} path (the same one companion_list_contacts/
# companion_search_contacts already use live) instead of a dedicated
# sync_request/sync_response leaf like SMS has -- the Android app already
# answers a "list" op there on every ~5s poll tick (CompanionOpsService.
# kt's handleRequestFamily("contacts")), so this needs NO companion-app
# change or reinstall to start working. A fresh opId every attempt (not a
# fixed one) avoids colliding with a real, concurrent model-initiated
# contacts lookup under the same family.

CONTACTS_SYNC_INTERVAL_S = 180.0  # same cadence as SMS -- a phone's contacts change rarely
CONTACTS_SYNC_RESPONSE_WAIT_S = 45.0
CONTACTS_SYNC_POLL_INTERVAL_S = 5.0


async def _contacts_sync_tick(workspace_dir: str) -> None:
    if not is_logged_in():
        return
    try:
        devices = await list_devices()
    except Exception as exc:  # noqa: BLE001 -- a bad tick must never kill the loop
        log_event("plugin:companion", "contacts_sync_device_list_failed", error=str(exc))
        return
    if not devices:
        return
    store = await asyncio.to_thread(load_contacts_store, workspace_dir)
    changed = False
    for device in devices:
        if await _contacts_sync_one_device(store, device["deviceId"], device.get("phoneNumber")):
            changed = True
    if changed:
        await save_contacts_store_async(workspace_dir, store)


async def _contacts_sync_one_device(store: dict[str, Any], device_id: str, phone_number: str | None) -> bool:
    from app.workspace_dir import WORKSPACE_DIR  # noqa: PLC0415

    if phone.is_local(WORKSPACE_DIR, device_id):
        try:
            contacts = await phone.call("/contacts/list")  # this phone: read here
        except Exception as exc:  # noqa: BLE001 -- no permission yet: nothing this time
            log_event("plugin:companion", "contacts_sync_local_failed", error=str(exc))
            return False
        replace_device_contacts(store, device_id, phone_number, contacts if isinstance(contacts, list) else [])
        return True
    op_id = uuid.uuid4().hex
    request_path = f"devices/{device_id}/contacts/requests/{op_id}"
    response_path = f"devices/{device_id}/contacts/responses/{op_id}"
    # expiresAt: the phone skips a request nobody is waiting for any more.
    expires_at = int((time.time() + BACKGROUND_REQUEST_LIFE_S) * 1000)
    await set_mine(request_path, {"op": "list", "status": "accepted", "expiresAt": expires_at})
    response: Any = None
    try:
        deadline = time.monotonic() + CONTACTS_SYNC_RESPONSE_WAIT_S
        while time.monotonic() < deadline:
            response = await get_mine(response_path)
            if response is not None:
                break
            await asyncio.sleep(CONTACTS_SYNC_POLL_INTERVAL_S)
    finally:
        await _safe_delete(request_path)
        await _safe_delete(response_path)
    if response is None:
        log_event("plugin:companion", "contacts_sync_no_response", device_id=device_id)
        return False
    if not isinstance(response, list):
        log_event("plugin:companion", "contacts_sync_malformed_response", device_id=device_id)
        return False
    replace_device_contacts(store, device_id, phone_number, response)
    log_event("plugin:companion", "contacts_sync_ok", device_id=device_id, count=len(response))
    return True


def start_contacts_sync_loop(workspace_dir: str, interval_s: float = CONTACTS_SYNC_INTERVAL_S) -> "asyncio.Task[None]":
    """Started once from main.py's startup hook, next to start_sms_sync_loop."""
    log_event("plugin:companion", "contacts_sync_loop_starting", interval_s=interval_s)

    async def _loop() -> None:
        try:
            if is_logged_in():
                await purge_abandoned_lookups(workspace_dir)
        except Exception as exc:  # noqa: BLE001 -- the sync runs even if the cleanup could not
            log_event("plugin:companion", "abandoned_lookups_purge_failed", error=str(exc))
        while True:
            await asyncio.sleep(interval_s)
            try:
                await _contacts_sync_tick(workspace_dir)
            except Exception as exc:  # noqa: BLE001 -- a bad tick must never kill the loop
                log_event("plugin:companion", "contacts_sync_tick_failed", error=str(exc))

    return supervise("companion_contacts_sync", _loop)
