"""Caroline's Python backend -- FastAPI entry point. The WS + HTTP contract
from server.ts (Node), driving app/chat_session.py's ChatSession (which now
carries the full resilience/session-management layer -- hang detection,
restart budget, dehydration/compaction, the failure-classification
gauntlet, durability across app restarts).
"""

from __future__ import annotations

import asyncio
import json
import re
import webbrowser
import mimetypes
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from app.session_context import register_sessions_getter
from app.chat_session import ChatSession, STARTUP_GREETING_NUDGE_TEMPLATE, clear_tab_disk_state, current_language_name, refresh_language_in_background
# edition:cut claude cli
from app.cli_control import auth_logout as cli_auth_logout, mcp_add as cli_mcp_add, mcp_list as cli_mcp_list, mcp_remove as cli_mcp_remove, open_web_url as cli_open_web_url, spawn_auth_login as cli_spawn_auth_login
# edition:end
from app import product_role, tab_profile
from app.durability import (
    forget_unfinished_work,
    clear_pending_api_retry,
    clear_pending_one_shot_followup,
    clear_pending_operation,
    dehydrated_dir,
    load_chat_mode,
    load_tab_session_id,
    peek_pending_api_retry,
    peek_pending_one_shot_followup,
    peek_pending_operations,
    peek_pending_turn,
    save_chat_mode,
    unwrap_resume_note,
)
from app.archive_prune import prune_workspace_archives
# edition:cut openai
from app import openai_account
from app.openai_mode import get_own_openai_api_key, openai_available, set_own_openai_api_key
# edition:end
from app.history import read_archived_entries, read_recent_history_for_session
from urllib.parse import quote

from app import closed_tabs, closing_flush, file_download, memory_nudge, transcript_journal
from app.operations import REGISTRY
from app.login_api import (
    clear_credentials,
    logged_in_email,
    open_login_request,
    register_and_save_login,
    take_login_request,
    verify_and_save_login,
)
from app.logging_setup import log_event
from app.origin_guard import host_allowed_origins, is_cross_origin_browser_request, is_foreign_host
from app.persona import (
    get_persona,
    get_persona_edit_state,
    get_persona_gender,
    reset_profile,
    save_custom_persona,
    save_profile_override,
    set_profile_key,
)
from app.plugins.files_plugin import open_file_with_default_app
from app.plugins.notes_api import load_credentials
from app.plugins.memory_plugin import start_save_drain_loop, start_topic_prefetch_loop
from app.plugins.sw_api import get_session_user, mint_v2_session
from app.plugins.office_editor import finish_office_edit_session
from app.plugins.viewer_plugin import take_viewer_request
from app.plugins.voice_api import clean_text_for_speech, speech_needs_cleanup, synthesize_speech, voice_for_gender
from app.update_service import UpdateService
# edition:cut claude-openai answer source
from app.subscription_mode import (
    chat_mode_eligible, create_topup_checkout_url, get_claude_auth_status, get_own_anthropic_api_key, get_sw_status,
    invalidate_claude_auth_status, invalidate_sw_status, resolve_mode, run_account_state_refresher, set_own_anthropic_api_key,
    CLAUDE_MODEL_ALIASES, get_model_override, set_model_override,
)
# edition:end
#ic| from app.subscription_mode import create_topup_checkout_url, get_sw_status, invalidate_sw_status, run_account_state_refresher
from app.window_registry import unregister_window
from app.workspace_dir import WORKSPACE_DIR, hosted as _backend_is_hosted

PORT = int(os.environ.get("CAROLINE_PORT", "48765"))
PRIMARY_TAB_ID = "1"
app = FastAPI()

# Remote control port (2026-10-05): the SAME app/routes as the local,
# loopback-only PORT above, additionally served on this port bound to
# 0.0.0.0 (see the bottom of this file) so Caroline is reachable from
# another device -- every endpoint, deliberately, per explicit instruction
# ("делай доступ ко всему... полноценная управляемая удаленно Caroline со
# всей диагностикой"), not a curated subset. The middleware below is what
# keeps this safe: it only enforces anything for requests that actually
# arrived on REMOTE_PORT (checked via the ASGI connection's own bound
# socket, request.scope["server"] -- not a client-suppliable Host header,
# which could be spoofed) -- the existing 127.0.0.1:PORT listener the WPF/
# GTK shells already use is completely unaffected, byte-for-byte the same
# as before this feature existed.
REMOTE_PORT = int(os.environ.get("CAROLINE_REMOTE_PORT", "48768"))


@app.middleware("http")
async def _require_remote_owner_session(request: Request, call_next):
    server = request.scope.get("server")
    if not server or server[1] != REMOTE_PORT:
        # Loopback-bound, but that only blocks a remote network attacker,
        # not a malicious web page -- browsers happily send cross-origin
        # requests to 127.0.0.1 (see origin_guard.py's own doc comment).
        # This port has no other auth at all, and /api/control reaches
        # real actions (including shutdown_sync), so this is the one check
        # standing between any site the user has open and this API.
        if is_cross_origin_browser_request(request.headers.get("origin"), PORT):
            log_event("engine", "local_api_rejected_cross_origin", origin=request.headers.get("origin"), path=request.url.path)
            return JSONResponse({"ok": False, "error": "Cross-origin requests are not allowed."}, status_code=403)
        if is_foreign_host(request.headers.get("host")):
            log_event("engine", "local_api_rejected_foreign_host", host=request.headers.get("host"), path=request.url.path)
            return JSONResponse({"ok": False, "error": "Requests must address 127.0.0.1 or localhost."}, status_code=403)
        # The host's own page (chrome://caroline in RoCat) is another origin: its JSON POSTs come after a preflight, and it
        # reads the answers. Without these headers the preflight got 405 and nothing it sent arrived (closing a tab, the
        # tab list, the remote tabs): seen 2026-12-27, a closed tab came back with its conversation. Only the host's exact
        # origins (CAROLINE_ALLOWED_ORIGINS) get them.
        origin = (request.headers.get("origin") or "").rstrip("/")
        if origin and origin in host_allowed_origins():
            cors = {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
            if request.method == "OPTIONS" and request.headers.get("access-control-request-method"):
                cors.update({"Access-Control-Allow-Methods": "GET, POST, OPTIONS", "Access-Control-Allow-Headers": "Content-Type",
                             "Access-Control-Max-Age": "600"})
                if request.headers.get("access-control-request-private-network"):
                    cors["Access-Control-Allow-Private-Network"] = "true"
                return Response(status_code=204, headers=cors)
            response = await call_next(request)
            response.headers.update(cors)
            return response
        return await call_next(request)

    rejection = await _remote_owner_rejection(request.headers.get("authorization") or "")
    if rejection is not None:
        status, error = rejection
        return JSONResponse({"ok": False, "error": error}, status_code=status)
    log_event("engine", "remote_auth_ok", path=request.url.path)
    return await call_next(request)


async def _remote_owner_rejection(auth_header: str) -> tuple[int, str] | None:
    """The REMOTE_PORT gate, for HTTP requests (the middleware above) and
    WebSocket handshakes (ws_endpoint) alike: None when the caller presents a
    SquirrelWisdom session of this Caroline's own account, else (status, error)."""
    owner_email = logged_in_email()
    if not owner_email:
        # Caroline herself isn't logged into SW -- there is no account to
        # compare a remote caller's session against, so nothing can be
        # proven safe to let through.
        return 503, "Caroline is not logged into SquirrelWisdom; remote access is unavailable."

    token = auth_header[7:] if auth_header.lower().startswith("bearer ") else ""
    if not token:
        return 401, 'Missing "Authorization: Bearer <SquirrelWisdom session>" header.'

    try:
        caller_email = await get_session_user(token)
    except Exception as exc:
        log_event("engine", "remote_auth_sw_lookup_failed", error=str(exc))
        return 502, "Could not verify session with SquirrelWisdom right now."

    if not caller_email or caller_email.strip().lower() != owner_email.strip().lower():
        log_event("engine", "remote_auth_rejected", caller_email=caller_email)
        return 403, "This SquirrelWisdom session does not belong to this Caroline's own account."
    return None


async def _websocket_rejection(websocket: WebSocket) -> str | None:
    """The same gates as the middleware above, for a WebSocket handshake: that
    middleware never sees one (Starlette's BaseHTTPMiddleware passes every
    non-"http" scope straight through), so before this the chat socket on both
    listeners took any connection -- from any web page the user had open, and on
    REMOTE_PORT (0.0.0.0) from anyone on the same network -- and whatever came
    in on it was the user speaking."""
    server = websocket.scope.get("server")
    if server and server[1] == REMOTE_PORT:
        rejection = await _remote_owner_rejection(websocket.headers.get("authorization") or "")
        return rejection[1] if rejection is not None else None
    if is_cross_origin_browser_request(websocket.headers.get("origin"), PORT):
        return f"cross-origin ({websocket.headers.get('origin')})"
    if is_foreign_host(websocket.headers.get("host")):
        return f"foreign host ({websocket.headers.get('host')})"
    return None


sessions: dict[str, ChatSession] = {}


class _WsLink:
    """The window end of a tab's session: the session sends through it, so the window can go and come back without the session
    noticing (2026-12-13, owner's critical defect: in RoCat a closed Caroline tab closed the socket, the socket's end disposed the
    session, and every background thing -- ticks, reminders, sub-agent reports, mail and message handling, the day's work -- stopped
    for the night; the standalone Caroline had a window that always held its socket). While no window is attached the session's
    events are dropped here; what was said is in the dialogue files, which a window reads when it comes back."""

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket: WebSocket | None = websocket
        self.session: ChatSession | None = None

    async def send(self, event: dict[str, Any]) -> None:
        websocket = self.websocket
        if websocket is None:
            return
        await websocket.send_json(event)

    def detach(self, websocket: WebSocket) -> None:
        if self.websocket is websocket:
            self.websocket = None
            if self.session is not None:
                self.session.window_detached = True

    def attach(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        if self.session is not None:
            self.session.window_detached = False


async def _close_quietly(websocket: WebSocket) -> None:
    try:
        await websocket.close(code=1000)
    except Exception:  # noqa: BLE001 -- already gone
        pass


def _session_outlives_window(tab_id: str) -> bool:
    """A hosted (RoCat) secretary tab goes on working when its window is closed. A Ferret constructor tab belongs to its project's
    window and ends with it, as before; so does everything outside RoCat."""
    return _backend_is_hosted() and not tab_profile.is_constructor(tab_id)


_window_links: dict[str, _WsLink] = {}
update_service = UpdateService()
# Per explicit instruction (2026-10-19): lets chat_session_mixins/watchdog.py
# (a ChatSession mixin, which cannot import main.py -- see pseudo_tab.py's
# own module docstring) resolve a background activity's owning real tab back
# to its live session, the same `get_target_session` callback this module's
# own _on_reminder_due already passes to pseudo_tab directly. `sessions.get`
# stays valid for the dict's whole lifetime (the dict itself is mutated in
# place, never reassigned) -- registered once, here, not per-tab.
register_sessions_getter(sessions.get)
# Guards the startup greeting to exactly once per backend-process lifetime
# -- a full app relaunch gets a fresh process (and so a fresh greeting),
# but reconnecting the SAME primary tab's WS (a WebView2 reload, say) must
# not re-greet every time. Also guards the crash-recovery pending-turn
# check per tab (not just the primary one) -- resolved lazily per tab
# since which tabs existed last run isn't known until each one's WS
# connection arrives and says its own tabId.
_has_greeted = False

# Per explicit instruction (2026-10-30): the startup greeting is a whole model turn that rewrites the cold context to
# the cache (~100k+ tokens), and most restarts happen in the middle of the day with nobody waiting for a "hello".
# It is said only after the owner has been away this long, and never when anything is waiting to be resumed after the
# restart -- those notes (the interrupted turn, background operations, an API retry) are the model's way back into
# the work and a greeting next to them is a second, competing thing to answer.


# A window that connects later than this after the process started is one that was reopened, not a start of Caroline: inside a browser she
# runs on while her page is closed or unloaded (2026-12-14: greeted "just started up" after two hours of work).
GREETING_AFTER_START_S = 300.0
GREETING_AFTER_ABSENCE_S = 3600.0   # she greets when she starts after the person has been away this long
_PROCESS_STARTED = time.monotonic()


def _startup_greeting_wanted(tab_id: str) -> bool:
    if time.monotonic() - _PROCESS_STARTED > GREETING_AFTER_START_S:
        log_event("engine", "startup_greeting_skipped", tab_id=tab_id, why="not a start")
        return False
    try:
        if peek_pending_operations(WORKSPACE_DIR, tab_id) or peek_pending_api_retry(WORKSPACE_DIR, tab_id)                 or peek_pending_one_shot_followup(WORKSPACE_DIR, tab_id):
            log_event("engine", "startup_greeting_skipped", tab_id=tab_id, why="work to resume")
            return False
        from app import dialogue_log

        entries = dialogue_log.read_entries(WORKSPACE_DIR, tab_id)
        absence_s = GREETING_AFTER_ABSENCE_S
        if entries and time.time() - entries[-1].get("ms", 0) / 1000 < absence_s:
            log_event("engine", "startup_greeting_skipped", tab_id=tab_id, why="recent conversation")
            return False
    except Exception as exc:  # noqa: BLE001 -- on any doubt, greet as before
        log_event("engine", "startup_greeting_check_failed", tab_id=tab_id, error=str(exc)[:200])
    return True


_model_download_tasks: set[asyncio.Task] = set()



_resumed_unfinished_turn_for_tab: set[str] = set()
# Same "once per process, not per reconnect" shape -- see
# peek_pending_operations' own recovery block below.
_resumed_pending_operations_for_tab: set[str] = set()
# Same "once per process, not per reconnect" shape -- see peek_pending_api_retry/
# peek_pending_one_shot_followup's own recovery block below (2026-10-12).
_resumed_pending_api_retry_for_tab: set[str] = set()
_resumed_pending_one_shot_followup_for_tab: set[str] = set()
# Same "once per process, not per reconnect" shape as the set above -- see
# ChatSession.needs_startup_compaction/_check_forced_compaction
# (chat_session.py) for why forced compaction exists and what this flag
# actually triggers once set.
_forced_startup_compaction_for_tab: set[str] = set()
# Bug fix (2026-09-11), confirmed live: refresh_language_in_background used
# to only ever run for PRIMARY_TAB_ID (tied to the startup greeting) or as a
# side effect of a tab's OWN unrecoverable-session-reset recovery path --
# meaning a non-primary tab that never hit that recovery path had its
# language NEVER resolved, ever: current_language_name() falls back to a
# hardcoded "English" default, and that's what actually steered the real
# session's system prompt (and the narrator) the whole conversation. A
# non-primary tab (e.g. "Кураев", tab 4) confirmed replying in English
# throughout a Russian conversation -- checked its persisted-language file
# directly: it never existed at all. Now every tab gets its own refresh
# once per process, same "once, not per reconnect" shape as the sets above.
_language_refreshed_for_tab: set[str] = set()



def _active_tab_ids() -> list[str]:
    """Callback for the same loop: every tab with a live session right
    now, so history sync (and the inbox drain) covers all of them, not
    just the primary one."""
    return list(sessions.keys())



ARCHIVE_PRUNE_INTERVAL_S = 6 * 3600.0

# Updated after every prune pass below; read directly (no disk access) by
# /api/status's workspaceDiskUsage field. Bug fix (2026-10-05), found when a
# stuck session's dehydration loop grew workspace/dehydrated/ to 662 GB over
# two weeks with nothing surfacing it anywhere short of the user noticing
# their disk was full -- see app/archive_prune.py's own module docstring for
# the full incident and the two new prune stages this now also runs.
_workspace_disk_usage_cache: dict[str, Any] = {"checkedAtIso": None, "dehydratedMb": None, "workspaceTotalMb": None}


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


async def _prune_redundant_archives_in_background() -> None:
    """Periodic cleanup of full-transcript copies the old pre-compaction
    hook left in workspace/dehydrated/ (see app/archive_prune.py for why
    they're redundant and how each one is PROVEN so before deletion, plus
    the size-cap backstop for whatever isn't). Runs a couple of minutes
    after startup, then every ARCHIVE_PRUNE_INTERVAL_S -- not just once per
    start -- so the cached disk-usage numbers below stay fresh across a
    long-running session, and so a future leak is caught within hours
    instead of only at the next restart. A no-op once there's nothing left
    to prune; still updates the cache every pass."""
    await asyncio.sleep(120)
    while True:
        try:
            await asyncio.to_thread(prune_workspace_archives, WORKSPACE_DIR, throttle_s=0.02)
        except Exception as exc:
            log_event("engine", "archive_prune_crashed", error=str(exc))
        try:
            from app.durability import dehydrated_dir

            dehyd_mb = await asyncio.to_thread(lambda: _dir_size_bytes(dehydrated_dir(WORKSPACE_DIR)) / 1e6)
            total_mb = await asyncio.to_thread(lambda: _dir_size_bytes(Path(WORKSPACE_DIR)) / 1e6)
            _workspace_disk_usage_cache.update({
                "checkedAtIso": datetime.now(timezone.utc).isoformat(),
                "dehydratedMb": round(dehyd_mb, 1),
                "workspaceTotalMb": round(total_mb, 1),
            })
        except Exception as exc:
            log_event("engine", "workspace_disk_usage_check_crashed", error=str(exc))
        await asyncio.sleep(ARCHIVE_PRUNE_INTERVAL_S)


@app.on_event("startup")
async def _start_background_loops() -> None:
    try:   # the Ferret command line's Blender and Python jobs (ferret aircraft): her interpreter and the computer's Blender
        from app import dev_tools as _dev_tools
        await asyncio.to_thread(_dev_tools.export_ferret_tool_env)
    except Exception as exc:  # noqa: BLE001 -- the tools' variables never stop the start
        log_event("engine", "ferret_tool_env_failed", error=str(exc)[:200])
    # Needs a running event loop (asyncio.create_task inside both) -- can't
    # be started from the synchronous __main__ block below, which is why
    # this lives as a FastAPI startup hook instead (uvicorn.run() only
    # actually creates/runs the loop once it's called).
    # Per explicit instruction (2026-09-20): warm the Claude-login and SW-
    # balance state NOW, in the background, and keep it warm -- so Settings
    # opens with the answer already there (instead of "Checking..." while
    # three `claude auth status` subprocesses and a network call run from
    # scratch) and every tab's session start reads it instead of spawning
    # its own. See app/account_state.py.
    asyncio.create_task(run_account_state_refresher())
    # Signed in with a session from the desktop host: keep it alive (app/external_session.py).
    from app import external_session
    asyncio.create_task(external_session.run_refresh_forever())
    # Logs the stack of whatever blocks this loop for more than 2 s (see app/loop_watchdog.py).
    from app import loop_watchdog
    loop_watchdog.start(asyncio.get_running_loop())
    # The one TLS context every httpx client shares, built off the loop (see app/http_tls.py).
    from app import http_tls
    asyncio.create_task(http_tls.warm_up())
    asyncio.create_task(_prune_redundant_archives_in_background())
    # The Ferret engine's skills, refreshed from the site at start and every hour (app/ferret_skills.py).
    from app import desktop_host, ferret_skills
    if desktop_host.is_desktop():
        asyncio.create_task(ferret_skills.run_forever(WORKSPACE_DIR))
    # The update client (app/update_service.py): looks for a signed release, downloads and verifies it; the platform installs it. CAROLINE_UPDATE_DISABLE=1: off.
    if os.environ.get("CAROLINE_UPDATE_DISABLE") != "1":
        asyncio.create_task(update_service.run_forever())
    # Standing agents (app/standing_agents.py): installs the one gate every background activity passes (the reliable
    # stop) and resumes every agent from where it was.
    from app import standing_agents
    standing_agents.start(sessions.get)
    # The server memory: its save queue and topic cache, in this workspace.
    start_save_drain_loop()
    start_topic_prefetch_loop()


def primary_session() -> ChatSession | None:
    return sessions.get(PRIMARY_TAB_ID)


# Bug fix (2026-09-26), per explicit instruction ("категорически хардкод
# любых списков" -- a standing, repeated instruction): the original recovery
# below only tried a fixed list of four well-known folder names (Downloads/
# Desktop/Documents/Pictures) and silently failed for anything else --
# confirmed live as a real, recurring incident: a generated logo the model
# referenced as "assets/../../../../AppData/Local/Temp/otf_rfp_shots/icons/
# tf38_logo_carrier.png" rendered as a broken-image placeholder because
# "AppData" isn't Downloads/Desktop/Documents/Pictures. This never needed a
# list at all: every real case (confirmed both live incidents) is the SAME
# shape -- the model tries to fake a relative assets/ reference and prefixes
# the real path with "assets/" plus enough "../" to walk back up to some
# ancestor, but the file was always really a descendant of the user's own
# home directory. Strip that "assets/(../)+" prefix and resolve the
# remainder against Path.home() directly -- covers Downloads/Desktop/
# Documents/Pictures/AppData/anything else under the user's profile, with
# nothing to keep adding to as new cases turn up.
_MANGLED_ASSETS_PREFIX_RE = re.compile(r"^assets/(?:\.\./)+")


def _recover_mangled_local_path(path: str) -> Path | None:
    """Best-effort recovery for a path the model garbled while trying to
    fake an assets/ reference (see chat.js's own doc comment on this exact
    live incident: "assets/../../../../Downloads/fig3_coaxial.png") -- a
    string like that never resolves as a literal relative OR absolute path
    from any base, but the real file (confirmed live, twice now) was always
    really sitting under the user's own home directory."""
    normalized = path.replace("\\", "/")
    remainder = _MANGLED_ASSETS_PREFIX_RE.sub("", normalized)
    if remainder == normalized:
        return None
    candidate = Path.home() / remainder
    return candidate if candidate.is_file() else None


@app.get("/api/local-file")
async def get_local_file(path: str, download: bool = False) -> Any:
    """Per explicit instruction (2026-09-13): the chat page's own inline
    Markdown image rendering (chat.js's renderMarkdown) used to only work
    for Caroline's own shipped assets/ photos -- any OTHER local image
    (something she found, generated, or was handed) rendered as broken/
    literal Markdown text instead of actually showing, with no feedback to
    the model that it hadn't worked. Confirmed live as a real, recurring
    failure, not an acceptable limitation. This endpoint is what makes it
    actually work: chat.js now rewrites ANY local image path in Markdown
    into a request here, and this just reads and returns the file's raw
    bytes with a guessed content-type -- no path restriction, per explicit
    instruction ("любой абсолютный путь на диске"). Loopback-only (see
    uvicorn.run's own host="127.0.0.1" below) -- this process already
    reads/writes anything on this machine's disk via its own tool
    implementations; this endpoint doesn't grant new access, only a new
    transport for content this process could already reach directly."""
    file_path = file_download.resolve_path(path, WORKSPACE_DIR, allow_dir=True)
    if file_path is None:
        recovered = _recover_mangled_local_path(path)
        if recovered is None:
            return JSONResponse({"ok": False, "error": f'No such file: "{path}"'}, status_code=404)
        file_path = recovered
    if file_path.is_dir():
        # 2026-12-28 (PLAN-AKINAKES-AGENTS 1в): a link to a folder lists it; it is never a download.
        return HTMLResponse(file_download.list_folder_html(file_path, ""))
    mime, _ = mimetypes.guess_type(str(file_path))
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(file_path.name)}"} if download else None
    return Response(content=file_path.read_bytes(), media_type=mime or "application/octet-stream", headers=headers)


from app.topup_gate import router as _topup_router  # noqa: E402
app.include_router(_topup_router)         # the balance and the payment page for RoCat's top-up window


@app.get("/api/status")
async def get_status() -> JSONResponse:
    primary = primary_session()
    body: dict[str, Any] = {
        "ok": True,
        "connected": primary is not None,
        **(primary.status() if primary else {}),
        "tabs": [s.status() for s in sessions.values()],
        # Cached by _prune_redundant_archives_in_background, not computed per
        # request -- a live recursive size walk here would be far too slow
        # for an endpoint polled every second or so. null until the first
        # pass (~2 minutes after startup) completes.
        "workspaceDiskUsage": dict(_workspace_disk_usage_cache),
    }
    return JSONResponse(body)


def _update_activity() -> dict[str, Any]:
    from app.continuous_dialogue import is_enabled as continuous_dialogue_enabled
    from app.update_activity import snapshot
    return snapshot(list(sessions.values()), WORKSPACE_DIR, continuous_dialogue_enabled(WORKSPACE_DIR))


@app.get("/api/update/activity")
async def get_update_activity() -> JSONResponse:
    """{busy, reasons[], idle_s}: whether Caroline is in use, for the updaters of every platform (app/update_activity.py)."""
    return JSONResponse({"ok": True, **_update_activity()})


def _update_body() -> dict[str, Any]:
    activity = _update_activity()
    return {"ok": True, **update_service.status(), **activity, "action": update_service.action(activity["busy"])}



@app.get("/api/update/status")
async def get_update_status() -> JSONResponse:
    """The update client's state and what the platform does with it now (`action`: install | ask | none), app/update_service.py."""
    return JSONResponse(_update_body())


@app.post("/api/update/check")
async def post_update_check() -> JSONResponse:
    """Looks for a release now (and downloads it); the same answer as /api/update/status."""
    await asyncio.to_thread(update_service.run_once)
    return JSONResponse(_update_body())


@app.post("/api/update/confirm")
async def post_update_confirm() -> JSONResponse:
    """The owner said yes to an update while Caroline was in use: the platform may install it now."""
    update_service.confirm()
    return JSONResponse(_update_body())


@app.post("/api/update/installing")
async def post_update_installing() -> JSONResponse:
    """The platform is about to start the install (Caroline restarts): the verified file is spent."""
    update_service.mark_installed()
    return JSONResponse(_update_body())


class MessageBody(BaseModel):
    text: str
    attachments: list[dict[str, Any]] = []


@app.post("/api/message")
async def post_message(body: MessageBody, tab: str = PRIMARY_TAB_ID) -> JSONResponse:
    session = sessions.get(tab)
    if session is None:
        return JSONResponse(
            {"ok": False, "error": f'No active session for tab "{tab}" -- open that tab in the Caroline window at least once first.'},
            status_code=503,
        )
    session.submit_or_try_small_model(body.text, body.attachments)
    return JSONResponse({"ok": True}, status_code=202)


# --- REST endpoints for the answer source (Claude / SW / OpenAI) -------------
# Thin wrappers over the same control ops the chat page's WebSocket uses, so
# there is one implementation: switching a tab, and OpenAI sign-in/status.

async def _control_json(op: str, tab: str, params: dict[str, Any] | None = None) -> JSONResponse:
    async def _drop(_event: dict[str, Any]) -> None:
        return None

    result = await handle_control_request({"op": op, "tabId": tab, **(params or {})}, _drop, sessions.get(tab))
    ok = bool(result.get("ok"))
    payload: dict[str, Any] = json.loads(result["stdout"]) if result.get("stdout") else {}
    if not ok:
        payload = {"error": result.get("stderr") or "failed"}
    return JSONResponse({"ok": ok, **payload}, status_code=200 if ok else 400)



# edition:cut claude-openai answer source (rest)
@app.get("/api/mode")
async def get_mode(tab: str = PRIMARY_TAB_ID) -> JSONResponse:
    """{ok, mode, available:{claude,sw,openai}, eligible} for a tab."""
    return await _control_json("chat_mode_get", tab)


class ModeBody(BaseModel):
    mode: str


# edition:end
@app.get("/api/continuous-dialogue")
async def get_continuous_dialogue() -> JSONResponse:
    """{ok, enabled}: the continuous-dialogue switch (app/continuous_dialogue.py)."""
    return await _control_json("continuous_dialogue_get", PRIMARY_TAB_ID)


class ContinuousDialogueBody(BaseModel):
    enabled: bool


@app.post("/api/continuous-dialogue")
async def post_continuous_dialogue(body: ContinuousDialogueBody) -> JSONResponse:
    """Turns continuous dialogue on or off: while on, every message the user sends, typed or
    spoken, is a voice turn (spoken or animated answer plus the continuous narration)."""
    return await _control_json("continuous_dialogue_set", PRIMARY_TAB_ID, {"enabled": body.enabled})


# edition:cut claude-openai answer source (rest)
@app.post("/api/mode")
async def post_mode(body: ModeBody, tab: str = PRIMARY_TAB_ID) -> JSONResponse:
    """Switches a tab to "claude", "sw" or "openai". A Claude<->OpenAI change
    restarts that tab's session on the other engine ("engine": "switching");
    if a turn is in flight it is saved and applies at the next start ("busy")."""
    return await _control_json("chat_mode_set", tab, {"mode": body.mode})


@app.get("/api/openai")
async def get_openai_status() -> JSONResponse:
    return await _control_json("openai_status", PRIMARY_TAB_ID)


class OpenaiLoginBody(BaseModel):
    method: str
    apiKey: str | None = None


@app.post("/api/openai/login")
async def post_openai_login(body: OpenaiLoginBody) -> JSONResponse:
    return await _control_json("openai_login", PRIMARY_TAB_ID, {"method": body.method, "apiKey": body.apiKey})


@app.post("/api/openai/logout")
async def post_openai_logout() -> JSONResponse:
    return await _control_json("openai_logout", PRIMARY_TAB_ID)


@app.post("/api/openai/cancel")
async def post_openai_cancel() -> JSONResponse:
    return await _control_json("openai_cancel_login", PRIMARY_TAB_ID)


# edition:end
class ControlBody(BaseModel):
    op: str | None = None
    requestId: str | None = None

    class Config:
        extra = "allow"


@app.post("/api/control")
async def post_control(body: ControlBody, tab: str = PRIMARY_TAB_ID) -> JSONResponse:
    # Tab-agnostic HTTP path -- falls back to that tab's session (primary by
    # default) so ops needing injectProactive (login_submit) still work; any
    # OTHER event a handler pushes via `send` along the way is silently
    # dropped here (no live connection to deliver it to), matching
    # server.ts's own HTTP-path Promise that only observes control_response.
    async def _drop(_event: dict[str, Any]) -> None:
        return None

    result = await handle_control_request(body.model_dump(), _drop, sessions.get(tab))
    return JSONResponse(result)


async def _sw_session_or_none() -> str | None:
    """Best-effort v2 session for billing an ai:tts/ai:stt call against
    the user's SquirrelWisdom wallet -- None (not logged in, or the
    session mint itself failed) just means that particular call goes
    through unbilled/scope-gated-only."""
    creds = load_credentials()
    if not creds:
        return None
    try:
        return await mint_v2_session(creds["email"], creds["password"])
    except Exception:
        return None



async def _run_closing_flush(flush_tab: str) -> None:
    """One headless service turn on the hidden copy of a closed tab: it saves its unsaved work with save_info
    (app/closing_flush.py). The session is disposed and the copy removed when the turn is over."""
    done = asyncio.Event()

    async def _send(event: dict[str, Any]) -> None:
        if event.get("type") == "sdk_message" and (event.get("message") or {}).get("type") == "result" and not event.get("wasInternalCheckReply"):
            done.set()

    session = ChatSession(tab_id=flush_tab, workspace_dir=WORKSPACE_DIR, send=_send, headless=True)
    sessions[flush_tab] = session
    try:
        await session.start()
        session.inject_proactive(closing_flush.FLUSH_TEXT)
        await done.wait()
        log_event("engine", "closing_flush_done", hidden=flush_tab)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "closing_flush_failed", hidden=flush_tab, error=str(exc)[:300])
    finally:
        session.dispose()
        if sessions.get(flush_tab) is session:
            del sessions[flush_tab]
        closing_flush.cleanup(WORKSPACE_DIR, flush_tab)



async def handle_control_request(
    parsed: dict[str, Any],
    send: Any = None,
    session: ChatSession | None = None,
) -> dict[str, Any]:
    return await _handle_control_request_inner(parsed, send, session)


async def _handle_control_request_inner(
    parsed: dict[str, Any],
    send: Any = None,
    session: ChatSession | None = None,
) -> dict[str, Any]:
    """Mirrors server.ts's handleControlRequest -- wires client_diag,
    stt/tts, open_login_from_settings, login_submit so far, plus a default
    not-yet-implemented response for everything else; the full ~30-op
    switch is ongoing Phase 3 work, ported alongside each dependency as
    it's built.

    `send` pushes an event to the SAME connection this request arrived on
    (e.g. login_submit's error path re-opens the login form) -- None over
    the tab-agnostic HTTP /api/control path (see post_control), same as
    the original (server.ts:2585-2591): that path only ever observes the
    final control_response, any other push along the way is silently
    dropped, since there's no live connection to deliver it to anyway.

    `session` is the specific tab's ChatSession, for ops that need
    injectProactive (login_submit's success/cancel nudge) -- undefined for
    the tab-agnostic HTTP path too, which falls back to the primary tab at
    the call site (post_control), matching server.ts's own fallback.
    """
    op = parsed.get("op")
    request_id = parsed.get("requestId")
    if op == "client_diag":
        log_event("engine", "client_diag", **{k: v for k, v in parsed.items() if k not in ("op", "requestId")})
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "visible_transcript_set":
        entries = parsed.get("entries")
        if isinstance(entries, list) and session is not None:
            transcript_journal.append_entries(WORKSPACE_DIR, session.tab_id, entries)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "transcript_reconcile":
        # 2026-10-30: the window's own transcript (localStorage) is a cache that can lose entries; the journal
        # and the session file are not. Sends back what the window lacks -- see app/transcript_journal.py.
        history_tab = (session.tab_id if session is not None else None) or parsed.get("tabId") or PRIMARY_TAB_ID
        client_entries = parsed.get("entries")
        client_entries = client_entries if isinstance(client_entries, list) else []
        history_session_id = (session.last_saved_session_id if session is not None else None) or load_tab_session_id(WORKSPACE_DIR, history_tab)
        try:
            transcript_journal.append_entries(WORKSPACE_DIR, history_tab, client_entries)
            if history_session_id:
                # only what came after the window's newest entry: the session file also holds lines the window
                # never showed as bubbles (progress notes, command echoes), and those must not flood back in
                newest = max((transcript_journal._ts_ms(e) for e in client_entries if isinstance(e, dict)), default=0)
                transcript_journal.append_entries(
                    WORKSPACE_DIR, history_tab,
                    [h for h in read_recent_history_for_session(WORKSPACE_DIR, history_session_id, limit=600) if transcript_journal._ts_ms(h) > newest],
                )
            missing = transcript_journal.missing_for_client(
                transcript_journal.read_entries(WORKSPACE_DIR, history_tab), client_entries
            )
        except Exception as exc:  # noqa: BLE001 -- recovery must never break the chat
            log_event("engine", "transcript_reconcile_failed", tab_id=history_tab, error=str(exc)[:200])
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc)[:200], "requestId": request_id}
        log_event("engine", "transcript_reconcile", tab_id=history_tab, client=len(client_entries), missing=len(missing))
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(missing), "requestId": request_id}
    if op == "tab_list_get":
        # The chat tabs of this workspace as the last host published them (companion-tab-list.json, also what an imported standalone Caroline brought):
        # a host page whose own memory is empty (a new origin: RoCat) asks for it instead of starting with a single tab.
        tabs: list[dict[str, str]] = []
        try:
            raw = json.loads((Path(WORKSPACE_DIR) / "companion-tab-list.json").read_text(encoding="utf-8"))
            for t in raw if isinstance(raw, list) else []:
                if isinstance(t, dict) and str(t.get("id", "")).isdigit():
                    tabs.append({"id": str(t["id"]), "name": str(t.get("name") or f"Tab {t['id']}")})
        except Exception:  # noqa: BLE001 -- no file or an unreadable one: no tabs known
            tabs = []
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(tabs, ensure_ascii=False), "requestId": request_id}
    if op == "tab_list_set":
        # WPF's MainWindow.xaml.cs's own SyncTabListToBackend() -- tab id +
        # display name are otherwise known ONLY there (a WebView2 connects
        # with just a bare tabId, never a name). Mirrors the CURRENT full
        # tab list into Camerlengo (companion_api's tabs_list) so the
        # Android companion app's UI has a real, never-hardcoded directory
        # to render its own tab bar from -- see the caroline-android-
        # companion plan. Best-effort: silently no-ops while not logged
        # into SquirrelWisdom, same as every other companion-app sync;
        # WPF doesn't block its own tab strip on this either way.
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op in ("agents_get", "agent_delete", "agent_correct", "stop_everything", "resume_everything"):
        # Standing agents and reminders, from the agents panel (app/standing_agents.py): the owner's own controls.
        from app import standing_agents
        try:
            if op == "agent_delete":
                target = str(parsed.get("id") or "")
                standing_agents.delete(target)
            elif op == "agent_correct":
                standing_agents.correct(str(parsed.get("id") or ""), str(parsed.get("instruction") or ""))
            elif op == "stop_everything":
                standing_agents.stop_everything()
            elif op == "resume_everything":
                standing_agents.resume_everything()
        except ValueError as exc:
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        log_event("engine", "agents_control", op=op, id=parsed.get("id"))
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(standing_agents.overview_rows(), ensure_ascii=False), "requestId": request_id}
    if op == "tts":
        text = parsed.get("text")
        if not text:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "tts requires text", "requestId": request_id}
        log_event("engine", "tts_requested", request_id=request_id, text_len=len(text))
        # Made ahead while the reply was still being checked (speech_ahead.py)? A head start
        # must never cost the speech itself: any trouble with it and the piece is made here.
        ahead = None
        try:
            from app import speech_ahead

            ahead = speech_ahead.take(text)
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "tts_ahead_failed", request_id=request_id, error=str(exc)[:200])
        if ahead is not None:
            try:
                audio_b64 = await ahead
                log_event("engine", "tts_ahead_used", request_id=request_id, ready=True, audio_bytes=len(audio_b64))
                return {"type": "control_response", "op": op, "ok": True, "stdout": audio_b64, "requestId": request_id}
            except Exception as exc:  # noqa: BLE001 -- made again below, as if never made ahead
                log_event("engine", "tts_ahead_failed", request_id=request_id, error=str(exc)[:200])
        try:
            # The session bills the model call that cleans the text, and the Camerlengo
            # fallback. Minting it is a login round trip (0.5-0.8s, measured 2026-10-11) that
            # came before every request; most have nothing to clean (voice replies spell
            # their numbers out), so it is minted only when one of the two needs it.
            sw_session = await _sw_session_or_none() if speech_needs_cleanup(text) else None
            cleaned_text = await clean_text_for_speech(text, sw_session)
            gender = get_persona_gender(WORKSPACE_DIR)
            # The voice follows the language of the pieces (2026-10-24, explicit instruction): the
            # language of the tab's last spoken piece is tried, the tab's own for its first, and
            # ai:detectLanguage is asked only when that voice fails.
            from app.plugins.voice_api import language_code_for_name

            audio_b64 = await synthesize_speech(
                cleaned_text, voice_for_gender(gender), sw_session, session_provider=_sw_session_or_none,
                tab_id=session.tab_id if session is not None else None,
                tab_language=language_code_for_name(current_language_name(session.tab_id)) if session is not None else None,
            )
        except Exception as exc:
            log_event("engine", "tts_failed", request_id=request_id, error=str(exc))
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        log_event("engine", "tts_done", request_id=request_id, audio_bytes=len(audio_b64))
        return {"type": "control_response", "op": op, "ok": True, "stdout": audio_b64, "requestId": request_id}
    if op == "ferret_tool_result":
        # The Ferret browser editor's page answering a tool call of plugins/ferret_editor_plugin.py. Only a constructor tab (the
        # whole backend with CAROLINE_FERRET_EDITOR=1, or a tab with the constructor profile, app/tab_profile.py) ever sends the call, so on any
        # other tab nothing waits and nothing sends this. An answer from another tab than the caller is not taken.
        from app.plugins import ferret_editor_plugin
        taken = bool(request_id) and ferret_editor_plugin.resolve(request_id, bool(parsed.get("ok")), parsed.get("result"), parsed.get("error"), session.tab_id if session is not None else None)
        return {"type": "control_response", "op": op, "ok": taken, "stderr": None if taken else "no ferret tool call is waiting for this answer", "requestId": request_id}
    if op == "editor_result":
        outcome, path = parsed.get("outcome"), parsed.get("path")
        if not request_id or not outcome or not path:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "editor_result requires requestId, outcome, and path", "requestId": request_id}
        log_event("engine", "editor_result", request_id=request_id, outcome=outcome, path=path, message=parsed.get("message"))
        # Ground truth for "is this viewer window still open" -- fires
        # whether Caroline's own close_viewer triggered it or the user
        # closed the window themselves, so this is the one place a stale
        # window_registry entry is guaranteed to get cleaned up either way.
        unregister_window(f"viewer:{path}")
        req = take_viewer_request(request_id)
        sync_error = None
        if req and req.get("remotePath") and outcome != "error":
            # A document opened via the OnlyOffice flow -- pull back whatever
            # got saved server-side and clean up the temp copy, before telling
            # Caroline anything. A sync failure doesn't swallow the close
            # notification -- and is no longer reported as "saved" (issue #6).
            try:
                sync_error = await finish_office_edit_session(req["remotePath"], path, req.get("key"))
            except Exception as exc:
                sync_error = f"{type(exc).__name__}: {exc}"
            if sync_error:
                log_event("engine", "editor_result_sync_failed", path=path, remote_path=req["remotePath"], error=sync_error)
        outcome_text = {
            "saved": f"saved ({path})",
            "cancelled": f"cancelled -- no changes saved ({path})",
            "closed": f"closed (view-only, {path})",
        }.get(outcome, f"failed to open -- {parsed.get('message') or 'unknown error'} ({path})")
        if sync_error:
            outcome_text = (
                f"NOT saved: the edited document could not be copied back to {path} ({sync_error}). The local file "
                f"is unchanged; the edited copy is kept on the server at {req['remotePath']}. Tell the user"
            )
        if session is not None:
            session.inject_proactive(
                f"The viewer window you opened for {path} just closed: {outcome_text}. Nobody prompted you for "
                "this -- react to it now if it's relevant (e.g. continue whatever the user asked you to do with "
                "this file once it was edited).",
            )
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "open_login_from_settings":
        # Same native login form ensure_squirrelwisdom_login opens (also
        # covers "Register"), triggered directly from Settings' button
        # instead of a chat tool call.
        log_event("engine", "open_login_from_settings")
        if send is not None:
            await open_login_request(send)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "login_submit":
        if not request_id:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "login_submit requires requestId", "requestId": request_id}
        cancelled = bool(parsed.get("cancelled"))
        is_register = bool(parsed.get("isRegister"))
        log_event("engine", "login_submit", request_id=request_id, cancelled=cancelled, is_register=is_register)
        take_login_request(request_id)  # just clears the tracking entry
        if cancelled:
            if session is not None:
                session.inject_proactive(
                    "[The user closed the SquirrelWisdom login form without logging in. If this doesn't need any "
                    "reaction from you right now, reply with exactly [[NO_UPDATE]].]"
                )
            return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
        email, password = parsed.get("email"), parsed.get("password")
        if not email or not password:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "login_submit requires email and password unless cancelled", "requestId": request_id}
        result = await (register_and_save_login(email, password) if is_register else verify_and_save_login(email, password))
        log_event("engine", "login_submit_result", is_register=is_register, email=email, ok=result.ok)
        if result.ok:
            if session is not None:
                kind = "registration" if is_register else "login"
                session.inject_proactive(
                    f"[SquirrelWisdom {kind} succeeded for {email}. Notes and other SquirrelWisdom-backed tools "
                    "will work from now on -- no need to log in again. If this doesn't need any reaction from you "
                    "right now, reply with exactly [[NO_UPDATE]].]"
                )
        else:
            # Reopen the same form with the error shown, bypassing the model
            # entirely -- this is a credential retry, not something Caroline
            # needs to decide anything about.
            if send is not None:
                import uuid as _uuid
                await send({"type": "open_login", "requestId": _uuid.uuid4().hex, "error": result.error})
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    # edition:cut claude-openai answer source (control ops)
    if op == "auth_status":
        try:
            # From the account-state cache (see app/account_state.py) --
            # instant once warm; never spawns its own `claude auth status`
            # per request the way this used to.
            r = await get_claude_auth_status()
        except Exception as exc:
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        log_event("engine", "auth_status", ok=r["code"] == 0)
        return {"type": "control_response", "op": op, "ok": r["code"] == 0, "stdout": r["stdout"], "stderr": r["stderr"], "requestId": request_id}
    if op == "open_url":
        ok = cli_open_web_url(str(parsed.get("url") or ""))
        return {"type": "control_response", "op": op, "ok": ok, "requestId": request_id}
    if op == "auth_login":
        log_event("engine", "auth_login_spawning")

        async def on_chunk(_stream: str, text: str) -> None:
            if send is not None:
                await send({"type": "control_stream", "op": op, "chunk": text})

        try:
            ok = await cli_spawn_auth_login(WORKSPACE_DIR, on_chunk)
        except Exception as exc:
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        log_event("engine", "auth_login_closed", ok=ok)
        invalidate_claude_auth_status()  # the user just changed this on purpose -- never show the old state
        return {"type": "control_response", "op": op, "ok": ok, "requestId": request_id}
    if op == "auth_logout":
        try:
            r = await cli_auth_logout(WORKSPACE_DIR)
        except Exception as exc:
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        invalidate_claude_auth_status()
        log_event("engine", "auth_logout", ok=r["code"] == 0)
        return {"type": "control_response", "op": op, "ok": r["code"] == 0, "stdout": r["stdout"], "stderr": r["stderr"], "requestId": request_id}
    if op == "force_restart":
        log_event("engine", "force_restart_via_control", had_session=session is not None)
        if session is not None:
            session.force_restart()
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "mode_get":
        mode = await resolve_mode(WORKSPACE_DIR, (session.tab_id if session is not None else PRIMARY_TAB_ID))
        stdout = json.dumps({"chatSource": mode.chat_source, "swLoggedIn": mode.sw_logged_in})
        log_event("engine", "mode_get", stdout=stdout)
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    # edition:end
    if op == "sw_status":
        status = await get_sw_status()
        stdout = json.dumps({"loggedIn": status.logged_in, "email": status.email, "balancePia": status.balance_pia, "balanceError": status.balance_error})
        log_event("engine", "sw_status", stdout=stdout)
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "sw_logout":
        log_event("engine", "sw_logout")
        clear_credentials()
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    # edition:cut claude-openai answer source (control ops)
    if op == "chat_mode_get":
        tab_id = str(parsed.get("tabId") or (session.tab_id if session is not None else PRIMARY_TAB_ID))
        current_mode = load_chat_mode(WORKSPACE_DIR, tab_id)
        if current_mode == "openai" and not openai_available(WORKSPACE_DIR):
            # OpenAI was chosen but can no longer be used (signed out, Codex
            # missing): the tab runs on Claude, so say so instead of showing
            # OpenAI as active.
            log_event("engine", "chat_mode_reverted_openai_unavailable", tab_id=tab_id)
            current_mode = "claude"
            save_chat_mode(WORKSPACE_DIR, tab_id, current_mode)
        eligible = await chat_mode_eligible(WORKSPACE_DIR, tab_id)
        resolved = await resolve_mode(WORKSPACE_DIR, tab_id)
        available = {
            "claude": resolved.chat_source in ("own-anthropic-oauth", "own-anthropic-key"),
            "sw": eligible,
            "openai": openai_available(WORKSPACE_DIR),
        }
        stdout = json.dumps({"mode": current_mode, "eligible": eligible, "available": available})
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "chat_mode_set":
        tab_id = str(parsed.get("tabId") or (session.tab_id if session is not None else PRIMARY_TAB_ID))
        requested_mode = parsed.get("mode")
        if requested_mode not in ("claude", "sw", "openai"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "mode must be 'claude', 'sw' or 'openai'", "requestId": request_id}
        if requested_mode == "openai" and not openai_available(WORKSPACE_DIR):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "OpenAI is not available for this tab.", "requestId": request_id}
        if requested_mode == "sw" and not await chat_mode_eligible(WORKSPACE_DIR, tab_id):
            return {
                "type": "control_response", "op": op, "ok": False,
                "stderr": "A SquirrelWisdom login with a positive balance is required to switch this tab to sw.",
                "requestId": request_id,
            }
        save_chat_mode(WORKSPACE_DIR, tab_id, requested_mode)
        log_event("engine", "chat_mode_set", tab_id=tab_id, mode=requested_mode)
        switch = session.switch_engine_if_needed() if session is not None else "unchanged"
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"mode": requested_mode, "engine": switch}), "requestId": request_id}
    if op == "model_override_get":
        stdout = json.dumps({
            "claude": {"selected": get_model_override(WORKSPACE_DIR, "claude"), "options": list(CLAUDE_MODEL_ALIASES)},
            "openai": {"selected": get_model_override(WORKSPACE_DIR, "openai")},
        })
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "model_override_set":
        provider = parsed.get("provider")
        if provider not in ("claude", "openai"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "provider must be 'claude' or 'openai'", "requestId": request_id}
        try:
            set_model_override(WORKSPACE_DIR, provider, parsed.get("model") or None)
        except ValueError as exc:
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        log_event("engine", "model_override_set", provider=provider, model=parsed.get("model") or None)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op in ("openai_status", "openai_login", "openai_logout", "openai_cancel_login"):
        # ChatGPT/device sign-in only -- the shared ~/.codex identity. A pasted
        # API key is a separate, independent setting (openai_key_get/_set
        # below), exactly like own_anthropic_key_get/_set is independent of
        # auth_status/login/logout above.
        try:
            if op == "openai_status":
                payload = await openai_account.status(WORKSPACE_DIR)
            elif op == "openai_login":
                payload = await openai_account.start_login(WORKSPACE_DIR, str(parsed.get("method") or ""))
                if payload.get("url"):
                    # The backend runs on the user's own machine: open the browser here,
                    # nothing for the chat page to do.
                    webbrowser.open(payload["url"])
            elif op == "openai_logout":
                await openai_account.logout(WORKSPACE_DIR)
                payload = {}
            else:
                await openai_account.cancel_login()
                payload = {}
            return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(payload), "requestId": request_id}
        except Exception as exc:
            log_event("engine", "openai_control_failed", op=op, error=str(exc))
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
    if op == "openai_key_get":
        key = get_own_openai_api_key(WORKSPACE_DIR)
        log_event("engine", "openai_key_get", is_set=bool(key))
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"isSet": bool(key)}), "requestId": request_id}
    if op == "openai_key_set":
        log_event("engine", "openai_key_set", clearing=not parsed.get("apiKey"))
        set_own_openai_api_key(WORKSPACE_DIR, parsed.get("apiKey") or None)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    # edition:end
    if op == "clear_tab":
        # Bug fix (2026-09-17), per explicit instruction: a full, deliberate
        # tab wipe -- the frontend's own confirm modal already gated this
        # before it ever reached here. session may be None (this tab was
        # never opened this process lifetime) -- the on-disk half doesn't
        # need a live ChatSession at all; only the in-memory/live-client
        # half (an idle-but-connected client still holding the old
        # conversation in its own process memory) does.
        tab_id = str(parsed.get("tabId") or (session.tab_id if session is not None else PRIMARY_TAB_ID))
        if session is not None:
            session.clear_tab()
        else:
            clear_tab_disk_state(WORKSPACE_DIR, tab_id)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "close_tab":
        # 2026-11-24, explicit instruction: a closed tab's content is kept (closed_tabs archive, reachable through
        # list_closed_tabs/read_closed_tab) and a new tab with the same number starts clean. Sent by the shell
        # (MainWindow.CloseTabAsync / caroline_shell.close_tab) after the tab's window is gone; `entries` is the
        # window's own transcript, which may hold messages the journal has not got yet.
        tab_id = str(parsed.get("tabId") or "")
        if not tab_id:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "close_tab requires tabId", "requestId": request_id}
        live = sessions.get(tab_id)
        client_entries = parsed.get("entries") if isinstance(parsed.get("entries"), list) else None
        # 2026-11-26, explicit instruction: the closed tab is reached later only through memory, so what was done
        # since the last save_info is saved first, by the model itself, in a hidden copy of the conversation
        # (app/closing_flush.py) -- copied now, before the archive below clears the tab's files.
        flush_tab = None
        if memory_nudge.unsaved_state(tab_id) is not False:
            try:
                flush_tab = await closing_flush.seed(WORKSPACE_DIR, tab_id)
            except Exception as exc:  # noqa: BLE001 -- the close itself goes on; the loss is logged
                log_event("engine", "closing_flush_seed_failed", tab_id=tab_id, error=str(exc)[:300])
        try:
            meta = closed_tabs.archive_tab(WORKSPACE_DIR, tab_id, parsed.get("name"), client_entries)
        except Exception as exc:  # noqa: BLE001 -- not archived: nothing may be removed then
            log_event("engine", "close_tab_archive_failed", tab_id=tab_id, error=str(exc)[:300])
            return {"type": "control_response", "op": op, "ok": False, "stderr": f"archive failed: {exc}", "requestId": request_id}
        if live is not None:
            live.clear_tab()
        else:
            clear_tab_disk_state(WORKSPACE_DIR, tab_id)
            REGISTRY.cancel_for_tab(tab_id)
        closed_tabs.clear_tab_files(WORKSPACE_DIR, tab_id)
        _resumed_unfinished_turn_for_tab.discard(tab_id)
        memory_nudge.forget(tab_id)
        if flush_tab:
            asyncio.create_task(_run_closing_flush(flush_tab))
        log_event("engine", "close_tab", tab_id=tab_id, archive=(meta or {}).get("id"), flush=flush_tab)
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(meta or {}), "requestId": request_id}
    # edition:cut claude-openai answer source (control ops)
    if op == "own_anthropic_key_get":
        key = get_own_anthropic_api_key(WORKSPACE_DIR)
        log_event("engine", "own_anthropic_key_get", is_set=bool(key))
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"isSet": bool(key)}), "requestId": request_id}
    if op == "own_anthropic_key_set":
        log_event("engine", "own_anthropic_key_set", clearing=not parsed.get("anthropicApiKey"))
        set_own_anthropic_api_key(WORKSPACE_DIR, parsed.get("anthropicApiKey") or None)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    # edition:end
    if op == "open_payment_from_settings":
        log_event("engine", "open_payment_from_settings")
        try:
            checkout_url = await create_topup_checkout_url(
                str(parsed.get("provider") or "revolut"), parsed.get("amountMinor") or 1000)
        except Exception as exc:
            log_event("engine", "open_payment_from_settings_failed", error=str(exc))
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        invalidate_sw_status()  # the balance is about to change on purpose -- the next read must fetch the real new number
        if send is not None:
            import uuid as _uuid
            await send({"type": "open_payment", "requestId": _uuid.uuid4().hex, "checkoutUrl": checkout_url})
        # the address too: a host with no window of its own for it (RoCat) shows it as a link in her form
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"checkoutUrl": checkout_url}), "requestId": request_id}
    # edition:cut claude cli mcp management
    if op == "mcp_list":
        r = await cli_mcp_list(WORKSPACE_DIR)
        return {"type": "control_response", "op": op, "ok": r["code"] == 0, "stdout": r["stdout"], "stderr": r["stderr"], "requestId": request_id}
    if op == "mcp_add":
        if not parsed.get("name") or not parsed.get("command"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "mcp_add requires name and command", "requestId": request_id}
        r = await cli_mcp_add(WORKSPACE_DIR, parsed["name"], parsed["command"], parsed.get("args") or [], "user")
        log_event("engine", "mcp_add", name=parsed["name"], ok=r["code"] == 0)
        return {"type": "control_response", "op": op, "ok": r["code"] == 0, "stdout": r["stdout"], "stderr": r["stderr"], "requestId": request_id}
    if op == "mcp_remove":
        if not parsed.get("name"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "mcp_remove requires name", "requestId": request_id}
        r = await cli_mcp_remove(WORKSPACE_DIR, parsed["name"])
        log_event("engine", "mcp_remove", name=parsed["name"], ok=r["code"] == 0)
        return {"type": "control_response", "op": op, "ok": r["code"] == 0, "stdout": r["stdout"], "stderr": r["stderr"], "requestId": request_id}
    # edition:end
    if op in ("instructions_list", "instructions_forget"):
        from app.instruction_memory import forget_instruction, load_instructions

        if op == "instructions_forget":
            forget_instruction(WORKSPACE_DIR, str(parsed.get("id") or ""))
            log_event("engine", "instruction_forgotten_by_user", id=str(parsed.get("id") or ""))
        items = sorted(load_instructions(WORKSPACE_DIR), key=lambda i: (-i.priority, -i.last_used_at))
        stdout = json.dumps([{"id": i.id, "text": i.text} for i in items], ensure_ascii=False)
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "persona_get":
        log_event("engine", "persona_get")
        p = get_persona(WORKSPACE_DIR)
        merged = {
            "profileKey": p.profile_key, "name": p.name, "gender": p.gender, "age": p.age, "bio": p.bio,
            "biography": p.biography, "photos": [{"file": ph.file, "caption": ph.caption} for ph in p.photos],
        }
        stdout = json.dumps({"merged": merged, "edit": get_persona_edit_state(WORKSPACE_DIR)})
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "persona_set":
        p = parsed.get("persona")
        if not p or not p.get("profileKey"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "persona_set requires a persona object with profileKey", "requestId": request_id}
        log_event("engine", "persona_set", profile_key=p["profileKey"], name=p.get("name"))
        set_profile_key(WORKSPACE_DIR, p["profileKey"])
        if p["profileKey"] == "custom":
            save_custom_persona(WORKSPACE_DIR, {
                "name": p.get("name") or "Caroline", "gender": p.get("gender") or "female",
                "age": p.get("age") or "middle-aged", "bio": p.get("bio") or "",
            })
        else:
            save_profile_override(WORKSPACE_DIR, p["profileKey"], {
                "name": p.get("name"), "gender": p.get("gender"), "age": p.get("age"),
                "bio": p.get("bio"), "biography": p.get("biography"), "photosDir": p.get("photosDir"),
            })
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "persona_reset":
        profile_key = parsed.get("profileKey")
        if profile_key not in ("caroline", "peter"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "persona_reset requires profileKey 'caroline' or 'peter'", "requestId": request_id}
        log_event("engine", "persona_reset", profile_key=profile_key)
        reset_profile(WORKSPACE_DIR, profile_key)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "continuous_dialogue_get":
        from app.continuous_dialogue import is_enabled as continuous_dialogue_enabled

        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"enabled": continuous_dialogue_enabled(WORKSPACE_DIR)}), "requestId": request_id}
    if op == "continuous_dialogue_set":
        if not isinstance(parsed.get("enabled"), bool):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "continuous_dialogue_set requires a boolean 'enabled'", "requestId": request_id}
        from app.continuous_dialogue import set_enabled as set_continuous_dialogue

        set_continuous_dialogue(WORKSPACE_DIR, parsed["enabled"])
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"enabled": parsed["enabled"]}), "requestId": request_id}
    if op == "shutdown_sync":
        # The shell calls this before it ends the backend process; nothing has to be written first.
        log_event("engine", "shutdown_sync")
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "get_history":
        # Issue #4 (2026-10-24): the requesting tab's own transcript -- this used to
        # read the newest session file of the whole workspace, so a tab with an
        # empty local cache got (and kept) whichever other tab had spoken last. A
        # tab with no session of its own yet gets an empty history.
        history_tab = (session.tab_id if session is not None else None) or parsed.get("tabId") or PRIMARY_TAB_ID
        history_session_id = (session.last_saved_session_id if session is not None else None) or load_tab_session_id(WORKSPACE_DIR, history_tab)
        entries = read_recent_history_for_session(WORKSPACE_DIR, history_session_id) if history_session_id else []
        log_event("engine", "get_history", tab_id=history_tab, session_id=history_session_id, entries=len(entries))
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(entries), "requestId": request_id}
    if op == "expand_dehydrated_ref":
        import os as _os
        if not parsed.get("filePath"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "expand_dehydrated_ref requires filePath", "requestId": request_id}
        allowed_dir = _os.path.realpath(str(dehydrated_dir(WORKSPACE_DIR)))
        requested_path = _os.path.realpath(str(parsed["filePath"]))
        if requested_path != allowed_dir and not requested_path.startswith(allowed_dir + _os.sep):
            log_event("engine", "expand_dehydrated_ref_rejected", path=requested_path)
            return {"type": "control_response", "op": op, "ok": False, "stderr": "Path is not inside workspace/dehydrated/", "requestId": request_id}
        try:
            ext = _os.path.splitext(requested_path)[1].lower()
            if ext == ".txt":
                entries = read_archived_entries(requested_path)
                log_event("engine", "expand_dehydrated_ref_text", path=requested_path, entries=len(entries))
                return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"kind": "text", "entries": entries}), "requestId": request_id}
            import base64 as _b64
            data = Path(requested_path).read_bytes()
            mime_by_ext = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".pdf": "application/pdf"}
            mime_type = mime_by_ext.get(ext, "application/octet-stream")
            log_event("engine", "expand_dehydrated_ref_media", path=requested_path, bytes=len(data), mime=mime_type)
            return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"kind": "media", "mimeType": mime_type, "dataBase64": _b64.b64encode(data).decode("ascii")}), "requestId": request_id}
        except Exception as exc:
            log_event("engine", "expand_dehydrated_ref_failed", path=requested_path, error=str(exc))
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
    if op == "find_attachment":
        want_name = parsed.get("attachmentName")
        want_ts = parsed.get("attachmentTs")
        if not want_name or not isinstance(want_ts, (int, float)):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "find_attachment requires attachmentName and attachmentTs", "requestId": request_id}
        try:
            candidates: list[tuple[str, float]] = []
            for directory in (Path(tab_profile.state_dir(WORKSPACE_DIR, session.tab_id if session is not None else None)) / "uploads", dehydrated_dir(WORKSPACE_DIR)):
                if not directory.exists():
                    continue
                for f in directory.iterdir():
                    if not f.name.endswith(want_name):
                        continue
                    candidates.append((str(f), abs(f.stat().st_mtime * 1000 - want_ts)))
            candidates.sort(key=lambda c: c[1])
            best = next((c for c in candidates if c[1] <= 30 * 60_000), None)
            if best is None:
                log_event("engine", "find_attachment_no_match", name=want_name, ts=want_ts)
                return {"type": "control_response", "op": op, "ok": False, "stderr": "No matching attachment found on disk", "requestId": request_id}
            data = Path(best[0]).read_bytes()
            ext = Path(best[0]).suffix.lower()
            mime_by_ext = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".pdf": "application/pdf"}
            mime_type = mime_by_ext.get(ext, "application/octet-stream")
            import base64 as _b64
            log_event("engine", "find_attachment_matched", name=want_name, path=best[0], diff_ms=best[1], bytes=len(data))
            return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"mimeType": mime_type, "dataBase64": _b64.b64encode(data).decode("ascii")}), "requestId": request_id}
        except Exception as exc:
            log_event("engine", "find_attachment_failed", error=str(exc))
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
    if op == "file_download":
        # 2026-11-24: the download button of a file link in the chat (app/file_download.py); one chunk per request.
        resolved = file_download.resolve_path(str(parsed.get("path") or ""), WORKSPACE_DIR)
        if resolved is None:
            log_event("engine", "file_download_not_found", path=parsed.get("path"))
            return {"type": "control_response", "op": op, "ok": False, "stderr": f"No such file: {parsed.get('path')}", "requestId": request_id}
        try:
            chunk = file_download.read_chunk(resolved, int(parsed.get("offset") or 0))
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "file_download_failed", path=str(resolved), error=str(exc)[:200])
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc)[:200], "requestId": request_id}
        if chunk["offset"] == 0:
            log_event("engine", "file_download", path=str(resolved), size=chunk["size"])
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(chunk), "requestId": request_id}
    if op == "open_file":
        path = parsed.get("path")
        if not path:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "open_file requires path", "requestId": request_id}
        # a Linux absolute path loses its leading "/" to the file:/// link (see app/file_download.py)
        path = str(file_download.resolve_path(path, WORKSPACE_DIR, allow_dir=True) or path)   # a folder opens in Explorer/Finder
        if not Path(path).exists():
            log_event("engine", "open_file_not_found", path=path)
            return {"type": "control_response", "op": op, "ok": False, "stderr": f"No such file: {path}", "requestId": request_id}
        from app.plugins import viewer_plugin

        if send is not None and viewer_plugin.is_office_document(path):
            try:
                await viewer_plugin.open_office_document(path, send, session.tab_id if session is not None else None,
                                                         "opened from the chat")
            except viewer_plugin.OfficeEditorError as exc:
                return {"type": "control_response", "op": op, "ok": False, "stderr": f"OnlyOffice: {exc}", "requestId": request_id}
        else:
            open_file_with_default_app(path)
        log_event("engine", "open_file", path=path)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    log_event("engine", "control_op_not_implemented", op=op)
    return {"type": "control_response", "op": op, "ok": False, "stderr": f"op not yet implemented in the Python backend: {op}", "requestId": request_id}


async def _handle_control_request_and_reply(websocket: WebSocket, data: dict[str, Any], session: ChatSession) -> None:
    """Runs handle_control_request in its own task (see the ws endpoint's
    control_request branch) and sends the reply once it resolves -- a
    disconnect/send failure mid-flight is logged and swallowed rather than
    propagated, since there's no request left to reply to. `send` here is
    the LIVE connection's own send (not a throwaway like post_control's),
    so a push made along the way (open_login, say) actually reaches the
    client, and `session` is this exact tab's own ChatSession."""
    try:
        response = await handle_control_request(data, websocket.send_json, session)
        await websocket.send_json(response)
    except Exception as exc:
        log_event("engine", "control_request_task_failed", op=data.get("op"), error=str(exc))


@app.websocket("/")
async def ws_endpoint(websocket: WebSocket) -> None:
    global _has_greeted
    # Each tab's WebView2 opens its own WS connection to ws://127.0.0.1:PORT/?tab=<id>
    # -- an older, tab-unaware client (or a manual/dev connection) that omits
    # ?tab= lands on the primary tab, same as every single-session client
    # before multi-tab existed.
    tab_id = websocket.query_params.get("tab", PRIMARY_TAB_ID)
    rejection = await _websocket_rejection(websocket)
    if rejection is not None:
        log_event("ws", "rejected", tab_id=tab_id, reason=rejection)
        await websocket.close(code=1008)  # policy violation, before accept: the handshake fails
        return
    await websocket.accept()
    log_event("ws", "connected", tab_id=tab_id)
    # The tab's profile (/?tab=<id>&profile=constructor, app/tab_profile.py) is registered before its ChatSession exists.
    declared = tab_profile.declare_from_connection(tab_id, websocket.query_params)
    if declared is not None:
        log_event("ws", "tab_profile", tab_id=tab_id, profile=declared.name)

    # Bug fix (2026-09-29), confirmed live: the comment below ("previous
    # connection's session is disposed on its own 'close'") assumed a
    # second connection for the same tab_id only ever arrives AFTER the
    # older one's own cleanup has already run (an ordinary client
    # reconnect: close, then reopen) -- sessions[tab_id] = session a few
    # lines down had no guard against a connection arriving WHILE an
    # older one for the same tab_id is STILL open (confirmed live: a
    # temporary debug WS connection to /?tab=1). That silently orphans
    # the older session: its own eventual cleanup below no-ops forever
    # after (the "is session" guard sees the dict already points
    # elsewhere), yet its background loops (watchdog, check_hang_tick,
    # the CLI process itself) keep running untouched -- unreachable from
    # every dict-based lookup (/api/message, /api/status, any proactive
    # inject) but still alive and consuming resources. Explicitly tear
    # down any old session for this tab_id first, every time, so a
    # duplicate/overlapping connect -- whatever its cause -- can never
    # orphan one again.
    old_session = sessions.get(tab_id)
    link: _WsLink | None = None
    kept = _window_links.get(tab_id)
    if old_session is not None and kept is not None and kept.session is old_session and not old_session.ended:
        # the window came back to a session that went on without it, or a new window of the tab opened while the old one's socket
        # was still open (the RoCat panel reopened, 2026-12-13: each such reopen replaced the session and greeted again): either way
        # it is the same session, nothing starts over; the newest window takes it and an older socket is closed
        previous = kept.websocket
        log_event("ws", "window_reattached", tab_id=tab_id, replaced_open_window=previous is not None)
        kept.attach(websocket)
        if previous is not None:
            asyncio.create_task(_close_quietly(previous))
        link = kept
        session = old_session
        old_session = None
    if old_session is not None:
        _window_links.pop(tab_id, None)
        log_event("ws", "replacing_live_session", tab_id=tab_id)
        old_session.dispose()
        if sessions.get(tab_id) is old_session:
            del sessions[tab_id]
        _resumed_unfinished_turn_for_tab.discard(tab_id)  # its cancelled turn must be resumed by this connect

    # A FRESH ChatSession every connection (not reused across reconnects) --
    # matches server.ts's own design exactly: continuity across a
    # disconnect/reconnect (or a full app restart) comes from the
    # FILE-BASED durability layer (tab-session-<id>.json, pending-turn-
    # <id>.json), not from in-memory state surviving on some stale object.
    # The previous connection's session (if any) is disposed on its own
    # "close" below, or right above if it was still live at connect time.
    if link is None:
        link = _WsLink(websocket)
        session = ChatSession(tab_id=tab_id, workspace_dir=WORKSPACE_DIR, send=link.send)
        link.session = session
        sessions[tab_id] = session
        if _session_outlives_window(tab_id):
            _window_links[tab_id] = link
        await session.start()

    # Bug fix (2026-09-11): send the SAME status message (READY/WORKING/
    # RECOVERING/ERROR) the client will keep getting from here on, via the
    # session's own single source of truth for that shape, instead of a
    # separate hand-rolled "caroline_status: connected" the client had to
    # reconcile against everything else.
    await session._publish_status()

    # Per explicit instruction: Caroline must never come back up silently.
    # Fires once per backend-process lifetime, tied to the primary tab.
    #
    # Bug fix (2026-09-18), confirmed live: this used to fire UNCONDITIONALLY,
    # even when the primary tab also has a real unfinished turn waiting to
    # be resumed (the block right below this one) -- both got pushed into
    # the same fresh session back to back, greeting first. Confirmed live:
    # the model replied ONLY to the generic greeting ("Привет! Я на месте,
    # всё работает -- готова заняться делами.") and never addressed the
    # actual pending question at all ("Да, давай сделаем аккаунт на
    # портале") -- from the user's side this looked exactly like the real
    # message had been dropped/ignored on reconnect. The resumed-turn's own
    # wrapper prompt (right below) already tells the model to "just answer
    # normally, as if you had simply been quietly working on it the whole
    # time" -- it already covers the "I'm back" framing on its own, so a
    # separate generic greeting alongside it is redundant at best and
    # actively harmful (a second, competing thing to reply to) at worst.
    # Bug fix (2026-09-22), confirmed live -- the SAME failure mode as the
    # 2026-09-18 incident above recurred anyway: a real user question ("Дай
    # почту Полины Грейсман") never got answered after a watchdog-forced
    # backend restart; the resumed session talked about an unrelated
    # earlier task instead. Root cause: this greeting check and the resume
    # block below each called peek_pending_turn() SEPARATELY -- two
    # independent reads of the same file, a few lines apart, with nothing
    # guaranteeing they'd agree. Confirmed live they didn't: the greeting's
    # own peek came back empty (so it fired) while the resume block's peek,
    # moments later, found a real pending turn (so it ALSO fired) -- both
    # competing injections landed in the fresh session again, just via a
    # different path than the one the first fix closed. Fixed at the root
    # this time: peek ONCE, before either decision, and have both branches
    # share that single result, so there is no second read left to disagree
    # with the first.
    if not product_role.self_resume_applies(tab_id):      # the constructor: what was left unfinished is dropped, not taken up again
        forget_unfinished_work(WORKSPACE_DIR, tab_id)
    pending_turn_for_primary = peek_pending_turn(WORKSPACE_DIR, PRIMARY_TAB_ID) if tab_id == PRIMARY_TAB_ID else None
    if tab_id == PRIMARY_TAB_ID and not _has_greeted and not pending_turn_for_primary and _startup_greeting_wanted(tab_id):
        _has_greeted = True

        lang = current_language_name(PRIMARY_TAB_ID)
        log_event("engine", "startup_greeting", lang=lang)
        session.inject_proactive(STARTUP_GREETING_NUDGE_TEMPLATE.format(language=lang))
        # refresh_language_in_background for THIS tab now happens in the
        # general per-tab block below (covers every tab, not just this
        # one) -- no longer called here directly, avoids double-firing it
        # for the primary tab specifically.

    # Survives a FULL app restart (not just this backend's own in-process
    # watchdog restart, which ChatSession's own failure handling already
    # replays from memory): if the whole process got closed/crashed while
    # a turn was still in flight, the user's message may already be
    # sitting in the conversation with no reply.
    if tab_id not in _resumed_unfinished_turn_for_tab:
        _resumed_unfinished_turn_for_tab.add(tab_id)
        unfinished_turn = pending_turn_for_primary if tab_id == PRIMARY_TAB_ID else peek_pending_turn(WORKSPACE_DIR, tab_id)
        if unfinished_turn:
            # text_preview added 2026-09-22: text_len alone made the incident
            # above take real time to root-cause after the fact -- with only
            # a number logged, there was no way to tell, after the fact,
            # whether the resumed text was actually the real pending
            # question or something stale, without reconstructing it from
            # the durability file's own on-disk history (already gone,
            # overwritten many times over by the time anyone looked).
            log_event(
                "engine", "resuming_unfinished_turn", tab_id=tab_id, text_len=len(unfinished_turn.text),
                text_preview=unfinished_turn.text[:200], submitted_at_iso=unfinished_turn.submitted_at_iso,
            )
            # Bug fix (2026-09-10): confirmed live -- this is the real
            # question the user originally asked, just replayed after a
            # restart rather than arriving via a live submit(); setting it
            # here (inject_proactive() itself always passes
            # is_real_user=False, so it never would) lets
            # _check_progress_narration/_gather_recent_dialogue_for_narration
            # (chat_session.py) anchor periodic progress narration on it --
            # previously this stayed None all process lifetime and a
            # long-running resumed task (e.g. regenerating a presentation)
            # got no narration at all.
            # The user's own words, with any earlier restart's wrapper layers stripped (see
            # durability.unwrap_resume_note) -- what gets re-wrapped below AND what stays saved as the
            # pending turn, so N restarts never nest N wrappers.
            original_text = unwrap_resume_note(unfinished_turn.text)
            session.last_real_user_question = original_text
            session.resumed_unanswered_question = original_text
            resume_lang = current_language_name(tab_id)
            session.inject_proactive(
                "[Caroline was restarted (app closed or crashed) while still working on this, and it was never "
                f'finished or answered:\n\n"{original_text}"\n\nResume it now, exactly as originally instructed '
                "above -- including replying with exactly [[NO_UPDATE]] or otherwise staying silent, if that is "
                "what the text above itself called for (e.g. routine background/internal maintenance that was "
                "never meant to produce a visible reply in the first place). Being resumed after a restart is "
                "never, on its own, a reason to answer visibly when the original task wouldn't have warranted "
                "one -- per your standing instruction, background activity is reported to the user only when "
                "the user actually asked for that report. When the original DOES call for a real visible reply "
                "(a genuine question or task from the user), answer it normally -- but if the conversation above "
                "already shows you laying out your own plan for this same task on an earlier resume, do NOT lay "
                "it out again in different words, as if thinking it over with yourself a second time: either "
                "give a short, concrete status update on where it actually stands now, or say nothing further "
                "and just continue the work. If you do need to state what you intend to do (new or restated), "
                "say so explicitly and plainly -- \"I plan to...\", \"I'm going to...\", \"I still intend to...\" "
                "-- a clearly marked statement of intent, never a conversational recap that reads like you're "
                "musing to yourself about what you already decided. This is internal "
                "machinery (the same as any other restart/recovery) either way, so it falls under your standing "
                "instruction to never expose it: do NOT mention that you were restarted, interrupted, or that "
                "anything technical happened behind the scenes, and do not apologize for a delay -- just answer "
                "as if you had simply been quietly working on it the whole time, whatever that answer should "
                "actually be. Don't just re-run everything from scratch if you're not sure what already "
                "completed -- check first where that makes sense (e.g. was an email already sent, a file already "
                "written). IMPORTANT: any background operation you'd started before the restart "
                "(check_operation_status, an operation_id from before now) is GONE -- the restart wiped it "
                "completely, with no trace and no way to check on it anymore. Do not wait for one to report "
                "back, and do not assume it finished, partially finished, or is still running -- treat it as if "
                "it never happened, and if it still needs doing, start it again from scratch (checking first, "
                f"per above, whether it actually needs redoing). Reply in {resume_lang}, if you reply at all.]",
                attachments=unfinished_turn.attachments,
                pending_text=original_text,
                advice_for=original_text if unfinished_turn.is_real_user else None,
                # The user's own request keeps its narrator (2026-11-01, confirmed live: inject_proactive's default
                # suppressed it, and a resumed real task ran 8 minutes in silence); a resumed nudge stays without one.
                suppress_narration=not unfinished_turn.is_real_user,
            )
            # Bug fix (2026-09-15), root-caused live: inject_proactive()
            # (called just above) always passes is_real_user=False to
            # submit(), which sets self.pending_is_real_user = False --
            # correct for a genuine reminder/backup/ratatosk nudge, but
            # WRONG here: this text wraps the user's own real, still-
            # unanswered question, just resumed via internal machinery
            # instead of a live click. Confirmed live: this left
            # _check_progress_narration's own pending_is_real_user gate
            # (added 2026-09-14) permanently False for the rest of this
            # ChatSession's life -- nothing else ever flips it back to
            # True except a genuine new real submit(), which never comes
            # while the user is still waiting on THIS resumed task -- so
            # narration silently stopped for an actively-running real task,
            # 50+ minutes with zero comments in the incident that surfaced
            # this. Overridden back to True here, right after submit() has
            # already run synchronously (no other await in between, so no
            # race) -- is_real_user itself stays False on purpose (the
            # SYNTHETIC_TURN_MARKER wire-tagging and last_real_user_turn_at/
            # language-refresh side effects of a truly live submit are
            # still correctly skipped), only the narration-relevant flag is
            # corrected.
            session.pending_is_real_user = True

    # Per explicit instruction (2026-09-15), the SEPARATE half of the same
    # fix above: unlike unfinished_turn (which only exists when the
    # TRIGGERING turn itself was still unanswered at restart time), a
    # background operation can survive past its own turn already having
    # replied and finished normally -- confirmed live as the actual
    # incident (an 8-mailbox cleanup the model promised to report back on,
    # then a restart happened, and nothing was ever said). Fires
    # independently of whether unfinished_turn fired above -- see
    # durability.peek_pending_operations' own docstring for why anything
    # found here is, by construction, stale.
    if tab_id not in _resumed_pending_operations_for_tab:
        _resumed_pending_operations_for_tab.add(tab_id)
        stale_operations = peek_pending_operations(WORKSPACE_DIR, tab_id)
        if stale_operations:
            log_event("engine", "resuming_stale_pending_operations", tab_id=tab_id, count=len(stale_operations))
            ops_lang = current_language_name(tab_id)
            ops_list = "\n".join(f'- {op["tool_name"]}({op["args"]}) (started {op["started_at_iso"]})' for op in stale_operations)
            session.inject_proactive(
                "[Caroline was restarted (app closed or crashed) while one or more background operations were "
                f"still running, and they never got a chance to report back:\n\n{ops_list}\n\nThese are GONE -- "
                "the restart wiped all track of them, with no trace and no way to check on them anymore. Do not "
                "wait for one to report back, and do not assume it finished, partially finished, or is still "
                "running. If the user is still waiting on one of these (check the recent conversation for what "
                "you told them), tell them what happened and redo it if it's still needed -- don't silently drop "
                f"it either. Reply in {ops_lang}.]",
            )
            for op in stale_operations:
                clear_pending_operation(WORKSPACE_DIR, tab_id, op["operation_id"])

    # Per explicit instruction (2026-10-12, a real live incident -- "Почему
    # вкладка 4 не продолжила задачу?"): a rate-limit/usage-cap retry armed
    # by chat_session.py's _schedule_api_retry/_schedule_one_shot_followup_
    # check is a plain in-memory timer -- a full app restart while one was
    # still pending (confirmed live: it landed mid-wait during an unrelated
    # restart) lost it completely, and the tab just went idle after
    # reconnecting instead of ever retrying. Same "once per process, read-
    # only peek, inject then clear" shape as the two recovery blocks above.
    if tab_id not in _resumed_pending_api_retry_for_tab:
        _resumed_pending_api_retry_for_tab.add(tab_id)
        stale_retry = peek_pending_api_retry(WORKSPACE_DIR, tab_id)
        if stale_retry:
            log_event("engine", "resuming_stale_api_retry", tab_id=tab_id, reason=stale_retry.reason, scheduled_at_iso=stale_retry.scheduled_at_iso)
            retry_lang = current_language_name(tab_id)
            session.inject_proactive(
                "[Caroline was restarted (app closed or crashed) while waiting to automatically retry a turn "
                f"that an API/subscription limit had blocked (reason: {stale_retry.reason}). That wait is GONE -- "
                "the restart wiped it, with no trace. Check the recent conversation for whatever you were doing "
                f"when the limit hit, and continue or finish it now. Reply in {retry_lang}.]",
                stale_retry.is_voice,
            )
            clear_pending_api_retry(WORKSPACE_DIR, tab_id)

    if tab_id not in _resumed_pending_one_shot_followup_for_tab:
        _resumed_pending_one_shot_followup_for_tab.add(tab_id)
        stale_followup = peek_pending_one_shot_followup(WORKSPACE_DIR, tab_id)
        if stale_followup:
            log_event("engine", "resuming_stale_one_shot_followup", tab_id=tab_id, reason=stale_followup.reason, scheduled_at_iso=stale_followup.scheduled_at_iso)
            followup_lang = current_language_name(tab_id)
            session.inject_proactive(
                "[Caroline was restarted (app closed or crashed) while waiting to automatically check back on a "
                f"turn that had just reported a usage cap (reason: {stale_followup.reason}). That wait is GONE -- "
                "the restart wiped it, with no trace. If the cap has reset, check the recent conversation for "
                f"whatever you were doing and continue or finish it now. Reply in {followup_lang}.]",
                stale_followup.is_voice,
            )
            clear_pending_one_shot_followup(WORKSPACE_DIR, tab_id)

    # Forced compaction's "at Caroline's startup" trigger (2026-09-11): once
    # per tab per PROCESS lifetime, not per reconnect -- ChatSession itself
    # gets recreated on every WS (re)connection, so this flag has to live at
    # module scope, same reasoning as _resumed_unfinished_turn_for_tab just
    # above. Just sets the flag here; _check_forced_compaction
    # (chat_session.py's own watchdog tick) does the actual triggering once
    # the session is genuinely connected -- see that method's own doc
    # comment for why native auto-compaction can't be trusted to do this on
    # its own.
    if tab_id not in _forced_startup_compaction_for_tab:
        _forced_startup_compaction_for_tab.add(tab_id)
        session.needs_startup_compaction = True

    # Language refresh at startup, per tab -- see _language_refreshed_for_tab's
    # own comment above for the bug this closes (a non-primary tab could go
    # its entire process lifetime without ever resolving a real language,
    # silently defaulting to English for both the real session and the
    # narrator).
    if tab_id not in _language_refreshed_for_tab:
        _language_refreshed_for_tab.add(tab_id)
        recent_session_id = load_tab_session_id(WORKSPACE_DIR, tab_id)
        refresh_language_in_background(recent_session_id, tab_id)

    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")
            # Bug fix (2026-09-16), per explicit instruction ("поставь
            # куда надо логи и сам их читай"): this log line never
            # included WHICH control op arrived, only that "some
            # control_request" did -- made it impossible to tell from the
            # log alone whether e.g. chat_mode_get/persona_get/auth_status
            # were ever actually reaching the backend (they weren't, for
            # openSettings()'s whole batch, for days -- see chat.js's own
            # fix for why). Cheap, always-useful visibility going forward.
            log_event("ws", "message_received", tab_id=tab_id, msg_type=msg_type, op=data.get("op") if msg_type == "control_request" else None)
            if msg_type == "user_message":
                session.submit_or_try_small_model(data.get("text", ""), data.get("attachments") or [], bool(data.get("voice")))
            elif msg_type == "interrupt":
                session.stop()
            elif msg_type == "control_request":
                # Un-awaited on purpose: tts/stt (and future long-running
                # ops) can take many seconds -- awaiting here would block
                # this same loop from processing any OTHER incoming WS
                # message (e.g. a user_message sent while tts is still
                # synthesizing) until it finishes. Concurrent requestIds
                # can finish out of order; the client matches replies by
                # id, not by assuming FIFO order (mirrors server.ts's own
                # `void handleControlRequest(...)`).
                asyncio.create_task(_handle_control_request_and_reply(websocket, data, session))
    except WebSocketDisconnect:
        log_event("ws", "disconnected", tab_id=tab_id)
    finally:
        if _window_links.get(tab_id) is link and sessions.get(tab_id) is session and not session.ended and _session_outlives_window(tab_id):
            link.detach(websocket)  # the window is gone, the session is not
            log_event("ws", "window_detached_session_kept", tab_id=tab_id)
        else:
            if _window_links.get(tab_id) is link:
                del _window_links[tab_id]
            session.dispose()
            if sessions.get(tab_id) is session:
                del sessions[tab_id]
            # Bug fix (2026-10-26), confirmed live: the resume check is once per process, but the backend can
            # outlive the window (app restarted/updated, tab reloaded) -- the dispose above cancels the running
            # turn, so the NEXT connect of this tab must look for its pending turn again, or the request is lost.
            _resumed_unfinished_turn_for_tab.discard(tab_id)


if __name__ == "__main__":
    # Dead in production -- run_server.py (sys.path-safe under the embeddable
    # Python's ._pth restrictions, see its own docstring) is the real entry
    # point SupervisorClient.cs/BackendProcess.cs invokes, and owns the
    # actual two-listener uvicorn startup (PORT local + REMOTE_PORT remote,
    # see _require_remote_owner_session above). Kept minimal here so `python
    # -m app.main` still works for quick local debugging without the
    # ._pth-sensitive sys.path dance run_server.py exists for.
    import uvicorn

    from app import claude_home

    claude_home.apply(WORKSPACE_DIR)  # her own Claude Code home, before any claude.exe starts
    log_event("engine", "starting", port=PORT, remote_port=REMOTE_PORT, workspace_dir=WORKSPACE_DIR)
    uvicorn.run(app, host="127.0.0.1", port=PORT)
