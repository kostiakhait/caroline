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
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from app import memory_turns
from app import dialogue_log as dialogue_log_module
from app import pseudo_tab
from app.session_context import register_sessions_getter
from app.chat_session import ChatSession, STARTUP_GREETING_NUDGE_TEMPLATE, clear_tab_disk_state, current_language_name, refresh_language_in_background
# edition:cut claude cli
from app.cli_control import auth_logout as cli_auth_logout, mcp_add as cli_mcp_add, mcp_list as cli_mcp_list, mcp_remove as cli_mcp_remove, open_web_url as cli_open_web_url, spawn_auth_login as cli_spawn_auth_login
# edition:end
from app import product_role, tab_profile, visual_service
from app.filler_packs import ensure_filler_packs
from app.phone import ON_PHONE
from app.durability import forget_unfinished_work, clear_pending_api_retry, clear_pending_one_shot_followup, clear_pending_operation, dehydrated_dir, has_chat_mode, load_chat_mode,load_tab_session_id, peek_pending_api_retry, peek_pending_one_shot_followup, peek_pending_operations, peek_pending_turn, save_chat_mode, unwrap_resume_note
from app.archive_prune import prune_workspace_archives
from app.stt_adaptation import apply_adaptation, observe_user_message
from app.stt_sanity import STT_SANITY_MODEL, STT_SANITY_REASONING, check_transcript
# edition:cut openai
from app import openai_account
from app.openai_mode import get_own_openai_api_key, openai_available, set_own_openai_api_key
# edition:end
from app.history import read_archived_entries, read_recent_history_for_session

from app import closed_tabs, closing_flush, file_download, memory_nudge, settings_mirror, transcript_journal, vault_backup, wizard
from app.operations import REGISTRY
from app.login_api import clear_credentials, is_logged_in, logged_in_email, open_login_request, register_and_save_login, take_login_request, verify_and_save_login
from app.logging_setup import log_event
from app.origin_guard import host_allowed_origins, is_cross_origin_browser_request, is_foreign_host
from app.mail_api import router as mail_router
from app.persona import get_persona, get_persona_edit_state, get_persona_gender, reset_profile, save_custom_persona, save_profile_override, set_profile_key
from app.plugins.files_plugin import open_file_with_default_app
from app.plugins.notes_api import load_credentials
from app.plugins.office_editor import finish_office_edit_session
from app.plugins.ratatosk_own_account import ensure_own_ratatosk_account, has_own_ratatosk_account, own_ratatosk_email
from app.plugins.companion_api import (
    AmbiguousDeviceError,
    NoPairedDeviceError,
    PhoneUnreachableError,
    UnknownDeviceError,
    device_or_all_request,
    list_devices as companion_list_devices,
    request_response as companion_request_response,
    resolve_device as companion_resolve_device,
    resume_companion_operations,
    request_tab_list_publish as companion_request_tab_list,
    INBOX_LOOP_INTERVAL_S as COMPANION_INBOX_INTERVAL_S,
    current_tab_list as companion_tab_list,
    on_tab_list_change as companion_tab_list_changed,
    remove_tab as companion_remove_tab,
    rename_tab as companion_rename_tab,
    tab_list_seq as companion_tab_list_seq,
    load_visible_transcript, save_visible_transcript, start_companion_inbox_loop, start_contacts_sync_loop, start_sms_sync_loop,
)
from app import remote_tabs
from app.plugins.companion_sms_store import (
    last_synced_at as companion_last_synced_at,
    list_all_threads as companion_list_all_threads,
    list_messages as companion_list_messages,
    list_threads as companion_list_threads,
    load_store as companion_load_sms_store,
)
from app.plugins.memory_plugin import start_save_drain_loop, start_topic_prefetch_loop
from app.sw_tier_stats import start_sync_loop as start_tier_stats_sync_loop
from app.plugins.scheduler_plugin import BACKUP_KIND, start_due_check_loop
from app.plugins.sw_api import get_session_user, mint_v2_session
from app.plugins.viewer_plugin import take_viewer_request
from app.plugins.voice_api import clean_text_for_speech, speech_needs_cleanup, synthesize_speech, transcribe_audio, voice_for_gender
from app import akinakes_channel, akinakes_org_settings, akinakes_sessions
from app.failure_classification import CC_CLI_LIMIT_PATTERN
from app.update_service import UpdateService
from app import delta_chat
from app.delta_channel import get_delta_channel_status, start_delta_channel
from app import notification_policy
from app.slack_channel import get_slack_channel_status, start_slack_channel
from app.telegram_channel import get_telegram_channel_status, start_telegram_channel
from app.discord_channel import get_discord_channel_status, start_discord_channel
from app.whatsapp_channel import get_whatsapp_channel_status, start_whatsapp_channel
from app.messenger_channel import get_messenger_channel_status, start_messenger_channel
from app import web_service_channel
from app.signal_channel import get_signal_channel_status, start_signal_channel
# edition:cut claude-openai answer source
from app.subscription_mode import (
    chat_mode_eligible, create_topup_checkout_url, get_claude_auth_status, get_own_anthropic_api_key, get_sw_status,
    invalidate_claude_auth_status, invalidate_sw_status, resolve_mode, run_account_state_refresher, set_own_anthropic_api_key,
    CLAUDE_MODEL_ALIASES, get_model_override, set_model_override,
)
# edition:end
#ic| from app.subscription_mode import create_topup_checkout_url, get_sw_status, invalidate_sw_status, run_account_state_refresher
from app.plugins.visual_models_plugin import (
    FACE_ANIMATION_BASE_URL,
    load_pending_visual_model_downloads,
    remove_pending_visual_model_download,
)
from app.visual_mode import (
    BUILTIN_MODEL_NAMES,
    BUILTIN_MODELS_BASE_URL,
    add_pending_builtin_download,
    background_downloads,
    MODEL_EXT,
    builtin_download_message,
    drop_legacy_model,
    is_enable_when_ready,
    is_visual_mode_enabled,
    load_pending_builtin_downloads,
    missing_builtin_models,
    models_dir,
    profile_supports_visual_mode,
    remove_pending_builtin_download,
    resolve_visual_model,
    builtin_space_problem,
    download_refused_message,
    space_problem,
    set_enable_when_ready,
    set_visual_mode_enabled,
    trigger_builtin_download_now,
)
from app.local_stt import is_local_stt_available, is_local_stt_enabled, set_local_stt_enabled, transcribe_local
from app.window_registry import unregister_window
from app.workspace_dir import WORKSPACE_DIR, hosted as _backend_is_hosted

PORT = int(os.environ.get("CAROLINE_PORT", "48765"))
PRIMARY_TAB_ID = "1"
# Her settings page in a browser tab of its own (chat.html?view=settings&tab=settings): a window with no chat session.
SETTINGS_TAB_ID = "settings"
# Headless Ratatosk owner-DM channel (see app/ratatosk_channel.py) -- a tab
# with no WebView2/WS connection at all, created lazily (only once there's
# an actual message to inject, not eagerly at backend startup) so a session
# that never opted into the Ratatosk integration never pays a whole extra
# MCP-heavy query() session for nothing.
RATATOSK_TAB_ID = "ratatosk"
# Per explicit instruction (2026-10-13), superseded (2026-10-15) by a PER-TAB
# pseudo-session instead of one shared one -- see app/pseudo_tab.py for the
# current design and why ("основная модель вообще не должна заниматься
# фоновыми задачами, только знать об их существовании"). The single shared
# "background" session this module used to own directly (BACKGROUND_TAB_ID)
# is gone; _on_reminder_due below now routes each reminder to its own real
# tab's pseudo-session via pseudo_tab.get_or_create_pseudo_session_sync.

# The hourly memory backup is no longer a reminder that wakes a model (2026-10-26): app/vault_backup.py copies the
# memory to Notes by code. The old reminder (kind BACKUP_KIND) is removed from the schedule at start-up.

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
        try:
            await websocket.send_json(event)
        except (WebSocketDisconnect, RuntimeError) as exc:
            # The window's socket closed before its receive loop noticed and detached it (2026-12-29, owner's screenshot: the
            # send into the closed socket -- "Unexpected ASGI message 'websocket.send', after sending 'websocket.close'" --
            # surfaced as a failure of the session's own engine, which cut the turn short, replayed it and showed the error in
            # the status line; 64 times in the log since 2026-12-16). A closed window is no window: this socket is detached and
            # the event dropped, as while no window is attached. Any other RuntimeError is not about the window and goes on up.
            if isinstance(exc, RuntimeError) and "close" not in str(exc):
                raise
            log_event("ws", "window_send_after_close", tab_id=getattr(self.session, "tab_id", None), event_type=event.get("type"),
                      error=str(exc)[:200])
            self.detach(websocket)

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
_ratatosk_session: ChatSession | None = None
# Per explicit instruction: the owner-DM channel must never go silent. A
# turn triggered by an owner message can end (SDK "result") WITHOUT ever
# calling ratatosk_send_message (a hung tool call plus a rate limit can
# produce a synthetic reply that never reaches Ratatosk at all, leaving the
# owner with no idea anything happened). Tracked per-turn: reset right
# before injecting an owner message(s), populated as ratatosk_send_message
# tool_use calls are observed, checked when that turn's "result" arrives.
#
# Bug fix (2026-09-23), per explicit instruction ("Там ответы идут в одну
# группу, а служебные... в другую" / "Кэролайн... невозможно остановить"):
# two real, previously-unfixed bugs in this owner-channel:
#
# 1. The old design was a single bool ("did SOME ratatosk_send_message
#    happen this turn") and the fallback notice always went to the DM --
#    if the owner's message came in a GROUP (not the DM they may never
#    check) and Caroline replied there successfully, the bool was still
#    True so no false notice fired; but if she genuinely failed to reply,
#    the notice landed in the DM instead of the group the owner was
#    actually watching. Now tracked as the actual SET of groupIds a
#    ratatosk_send_message call targeted, compared against the actual set
#    of groupIds that had new messages THIS turn (_ratatosk_turn_origin_
#    group_ids) -- the fallback notice goes to each origin group that
#    didn't get a reply, not blindly to the DM. DM stays as the last-resort
#    target only when no origin group is known at all (should not happen
#    for a genuine owner-channel turn, but is the honest fallback if it
#    ever does).
# 2. Every "result" on this session used to trigger the check, including
#    this SAME session's own internal post-turn completion check re-asking
#    itself "did you actually finish?" -- a turn that legitimately answers
#    that with a bare [[NO_UPDATE]] (nothing more to say, the real work was
#    already done and sent in the PRIOR turn) looked identical to a genuine
#    turn that got no reply at all, so it falsely told the owner "sorry,
#    couldn't reply" after turns that had, in fact, already replied.
#    ChatSession now tags exactly this case (wasInternalCheckReply, see
#    chat_session.py's own "result" envelope) so it can be skipped here.
_ratatosk_turn_origin_group_ids: list[str] = []
_ratatosk_turn_replied_group_ids: set[str] = set()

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
        from app import owner_settings
        absence_s = float(owner_settings.get(WORKSPACE_DIR, "greeting.after_absence_minutes")) * 60
        if entries and time.time() - entries[-1].get("ms", 0) / 1000 < absence_s:
            log_event("engine", "startup_greeting_skipped", tab_id=tab_id, why="recent conversation")
            return False
    except Exception as exc:  # noqa: BLE001 -- on any doubt, greet as before
        log_event("engine", "startup_greeting_check_failed", tab_id=tab_id, error=str(exc)[:200])
    return True


_has_sent_visual_mode_config = False
_model_download_tasks: set[asyncio.Task] = set()


def _spawn_model_downloads(work) -> None:
    task = asyncio.create_task(work)
    _model_download_tasks.add(task)
    task.add_done_callback(_model_download_tasks.discard)


async def _start_background_model(send, name: str | None) -> None:
    """Sends one built-in model's download if the disk has room for what the character still lacks."""
    if not name or send is None:
        return
    problem = await builtin_space_problem(missing_builtin_models(WORKSPACE_DIR) or [name])
    if problem:
        # No room for it within the tenth the models and the cache share: nobody asked for it, so nothing is said to the
        # person; the next start of the backend asks again (the cache may have shrunk, the disk may have room).
        background_downloads.stop()
        log_event("engine", "visual_model_background_skipped", model_name=name, reason=problem)
        return
    log_event("engine", "visual_model_background_download_start", model_name=name, queued=list(background_downloads.queue))
    await send(builtin_download_message(name))


def drop_legacy_model_safely(name: str) -> bool:
    """The old .xcfa goes once the verified .fxa is there. A file the renderer still holds open (Windows) stays and is
    removed at the next start (_start_model_downloads)."""
    try:
        return drop_legacy_model(name)
    except OSError as exc:
        log_event("engine", "visual_model_legacy_remove_failed", model_name=name, error=str(exc))
        return False


async def _start_model_downloads(send) -> None:
    """Once per backend process, for the first window: downloads that were waiting, then the selected character's models."""
    for name in BUILTIN_MODEL_NAMES:
        drop_legacy_model_safely(name)
    _spawn_model_downloads(ensure_filler_packs())
    # A purchased model bought with no window open (or still unfinished when the app closed).
    for name in list(load_pending_visual_model_downloads()):
        if (Path(models_dir()) / f"{name}{MODEL_EXT}").exists():
            remove_pending_visual_model_download(name)
            continue
        url = f"{FACE_ANIMATION_BASE_URL}{name}{MODEL_EXT}"
        problem = await space_problem([(name, url)])
        if problem:
            await send(download_refused_message(problem))
            continue
        log_event("engine", "visual_model_download_flush", model_name=name)
        await send({"type": "visual_model_download_start", "modelName": name, "url": url, "shaUrl": f"{url}.sha256"})

    # What the Settings toggle asked for and has not arrived. Files of a character no longer selected are not fetched.
    wanted = missing_builtin_models(WORKSPACE_DIR)
    waiting: list[str] = []
    for name in list(load_pending_builtin_downloads(WORKSPACE_DIR)):
        if name in wanted:
            waiting.append(name)
        else:
            remove_pending_builtin_download(WORKSPACE_DIR, name)
    if waiting:
        problem = await builtin_space_problem(wanted)
        if problem:
            await send(download_refused_message(problem))
            return
        # A pending file can only come from the toggle: the feature is switched on when the files have arrived.
        set_enable_when_ready(WORKSPACE_DIR, True)
        for name in waiting:
            log_event("engine", "visual_model_builtin_download_flush", model_name=name)
            await send(builtin_download_message(name))
    await _start_background_model(send, background_downloads.begin(WORKSPACE_DIR, set(waiting)))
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


REMINDER_DIALOGUE_WINDOW_MINUTES = dialogue_log_module.OWNER_DIALOGUE_WINDOW_MINUTES

# 2026-11-27, live: the turn of a reminder about a shop discount read the dialogue, took up the owner's unfinished letter
# and tried to send it.
REMINDER_SCOPE_RULE = (
    "This turn is about THIS reminder and nothing else. Anything else you see (the owner's dialogue, open requests, "
    "drafts, unanswered questions, errors) is context only and belongs to their own chat: do not continue it, retry it, "
    "answer it, report on it or send anything for it. Send nothing to anyone unless this reminder itself asks for it."
)


# 2026-12-02: a reminder's own text is written once and kept for months (a report set up in October still said to
# report every unimportant letter in a line, to mark reported mail read, and not to raise discussed matters again),
# while the owner's rules and the mail and message rules move on. What is newer wins.
REMINDER_PRECEDENCE_RULE = (
    "\n\nThis reminder's text was written when it was set up. Where it differs from the owner's standing instructions "
    "or from the rules the tools give now -- what each letter's `report` field says to report or skip, which letters "
    "may be marked read, important letters and messages that come back in every report until the owner reacts -- "
    "those win over the reminder's text."
)


def _owner_dialogue_for_reminder(real_tab_id: str) -> str:
    """The owner's dialogue in the tab that scheduled the reminder, last 24 hours, as the window showed it.

    2026-11-19, live: a reminder fires into a FRESH pseudo-session (fresh=True below), whose own dialogue files are
    empty, so the 18:00 mail report asked again about a court motion the owner had settled at 12:18 ("ничего не
    делаем") and a LinkedIn contact he had dismissed at 14:04 ("неинтересно, проехали"). lastReport carries only
    what Caroline said last time, never what the owner answered. Withheld text is left out: the owner never saw it."""
    from app import dialogue_log

    try:
        entries = dialogue_log.read_entries(WORKSPACE_DIR, real_tab_id)
        picked = dialogue_log.select(
            entries, limit=dialogue_log.MAX_LIMIT, since_minutes=REMINDER_DIALOGUE_WINDOW_MINUTES, include_withheld=False,
        )
    except Exception as exc:  # noqa: BLE001 -- the reminder still runs, as before, without it
        log_event("engine", "reminder_owner_dialogue_failed", tab_id=real_tab_id, error=str(exc)[:200])
        return ""
    if not picked:
        return ""
    return (
        "\n\nYour dialogue with the owner in their chat over the last 24 hours (both sides, as the window showed "
        "it, oldest first). What the owner decided, answered, declined or closed there stands: never ask again "
        "about a matter he already answered or dismissed, and never put it in the report as something waiting for "
        "his decision. Mention such a matter only if something actually new about it arrived after his answer, and "
        "then say what is new. Matters you already reported in this dialogue are not new either, unless they "
        f"changed:\n---\n{dialogue_log.render(picked)}\n---"
    )


def _rules_first() -> str:
    """The reminder's text is as old as the reminder; the rules the user gave since are not."""
    from app.instruction_memory import load_instructions

    if not load_instructions(WORKSPACE_DIR):
        return ""
    return ("The user's standing instructions outrank the text of this reminder and what you reported for it before: "
            "where they differ, follow the instructions.\n\n")


# Follow-ups held while their tab was working (see _on_reminder_due): their firing is told to do only what is left.
_DEFERRED_WHILE_TAB_WORKED: set[str] = set()


def _on_reminder_due(reminder: dict[str, Any]) -> bool:
    """Ported from server.ts's startDueCheckLoop callback. Reminders are
    Caroline's own proactive behavior (memory backup, checking things), not
    something that should fire once per open tab -- and, per explicit
    instruction (2026-10-13), not something that should run in a real tab's
    own live conversation at all anymore. Per explicit instruction
    (2026-10-15): each reminder now carries the real tab_id of whichever
    session scheduled it (scheduler_plugin.schedule_reminder) and fires into
    THAT tab's own pseudo-session (app/pseudo_tab.py), not a single shared
    one -- still checked against that SAME real tab's own live-dialog state
    below (has_live_dialog), since whether it's a good moment to surface a
    RELAYED reply is still that tab's own concern, unchanged by where the
    underlying work actually runs. Background tasks wait for a quiet moment
    instead of interrupting a live back-and-forth; priority tasks (the
    default) fire regardless."""
    real_tab_id = reminder.get("tabId") or PRIMARY_TAB_ID
    owner = sessions.get(real_tab_id)
    if reminder.get("priority") == "background" and owner is not None and owner.has_live_dialog():
        return False
    # A follow-up of hers waits while the tab itself is working (2026-12-25, live: her 01:45 and 02:00 returns to the
    # Play Console upload fired while the owner's own message about it was being worked on, and two of her worked on
    # the same thing at once -- four browser opens in seven seconds). The scheduler asks again on its next tick; the
    # firing then does only what the conversation left (_DEFERRED_WHILE_TAB_WORKED). A recurring routine is not held.
    event_kind = reminder.get("eventType") or ("service" if reminder.get("kind") == BACKUP_KIND else "user")
    if event_kind == "user" and not reminder.get("cron") and owner is not None and owner.turn_pending:
        if reminder.get("id") and reminder["id"] not in _DEFERRED_WHILE_TAB_WORKED:
            _DEFERRED_WHILE_TAB_WORKED.add(reminder["id"])
            log_event("engine", "reminder_deferred_tab_working", reminder_id=reminder["id"], tab_id=real_tab_id)
        return False
    # The previous firing of this same reminder is still waiting out a usage
    # cap in its own session (pseudo_tab.is_waiting_on_retry): that turn
    # runs when the cap lifts, once, for all the firings missed meanwhile.
    # Counted as delivered so the schedule moves on to the next time.
    if pseudo_tab.is_waiting_on_retry(real_tab_id, reminder["id"]):
        noted = pseudo_tab.note_missed_firing_on_waiting_session(
            real_tab_id, reminder["id"],
            f"⏰ This reminder came due again ({reminder.get('dueAtIso')}) while you were waiting out the usage cap: "
            f"{reminder.get('note')}\n\nWhen you resume, do the check fresh as of now -- don't just finish the older "
            "one -- and report the current state.",
        )
        log_event("engine", "reminder_coalesced_into_waiting_turn", reminder_id=reminder.get("id"), due_at=reminder.get("dueAtIso"), waiting_session_noted=noted)
        return True
    # activity_id = this reminder's own id (2026-10-19, per-activity pseudo-
    # sessions): a recurring reminder reuses its own id every firing, so
    # each firing's pseudo-session is a fresh instance of "this reminder's
    # own thread" -- never shared with a DIFFERENT reminder or sub-agent.
    # fresh=True (2026-10-29): every firing is a new conversation, not the next turn of all
    # the earlier ones; lastReport below is what it keeps of them.
    pseudo = pseudo_tab.get_or_create_pseudo_session_sync(real_tab_id, reminder["id"], sessions.get, fresh=True)
    if pseudo is None:
        return False  # still starting up -- the scheduler retries on its own next tick
    # Bug fix (2026-09-11), per explicit instruction: used to pass
    # is_backup_nudge as inject_proactive()'s old "silent" flag -- a
    # whole-session switch that (a) couldn't actually force quiet once a
    # real conversation had already made the session "not silent" (an
    # AND-latch only ever moves toward "not silent", never back) and (b)
    # had nothing to do with THIS specific reply's own content. Whether
    # this reply is worth showing is now the model's own per-reply call,
    # via the existing [[NO_UPDATE]] sentinel.
    #
    # Per explicit instruction (2026-10-07): every reminder now carries a
    # general eventType ("service" or "user", see scheduler_plugin.py's
    # EVENT_TYPES) -- falls back to "service" for the one pre-existing
    # reminder that predates this field (the recurring vault-backup-hourly
    # one, identified by its own "kind" tag) rather than requiring that
    # already-scheduled instance to be hand-edited; any other reminder
    # missing the field (scheduled before this existed) defaults to "user",
    # preserving its previous always-report behavior. Neither kind ever
    # gets live progress-narrator chatter (suppress_narration=True below,
    # see current_turn_suppress_narration's own doc comment) -- the
    # difference is only in what the FINAL reply is told to do.
    event_type = reminder.get("eventType") or ("service" if reminder.get("kind") == BACKUP_KIND else "user")
    if event_type == "service":
        instruction = (
            "Nobody prompted you for this -- it's routine background/service maintenance that doesn't concern "
            "the user directly. Act on it now, silently. Reply with exactly [[NO_UPDATE]] when done, unless "
            "something is actually broken and needs the user's attention -- don't narrate or report on routine "
            "success."
        )
    elif reminder.get("whose") == "owner":
        # The owner's reminder that his calendar cannot hold (scheduler_plugin: a rhythm it has no rule for) -- the only
        # owner's one left in her schedule (2026-12-27).
        instruction = (
            "Nobody prompted you for this -- it is the OWNER's reminder: he is to be reminded of something of his. Tell him "
            "now, in your own words, addressed to him, in one clear message that begins by saying what you are reminding "
            "him of. Do not take his matter on yourself. " + REMINDER_SCOPE_RULE
        )
    elif not reminder.get("cron"):
        # Her own one-off reminder is a note to herself, not to the owner (2026-12-27, live: her return to the Play Console
        # release told the owner "Напоминаю о подготовке..." instead of doing it; the instruction said to begin "by saying
        # what you are reminding them of", from the days when these were the owner's reminders, before 2026-12-09).
        instruction = (
            "Nobody prompted you for this -- it is your own reminder to yourself, set on your own initiative. Its note is "
            "addressed to YOU, not to the owner: do the work it names now, yourself, to the end, with your tools. Never pass "
            "the note on to the owner and never remind him of your own work -- that is not doing it. Don't narrate what "
            "you're doing while you work (no step-by-step \"now checking X\" commentary). When you're actually done, tell "
            "the owner the outcome in one clear message; if the work stops at something only he can give (a decision, an "
            "approval, a code), tell him exactly what you need. Where the note itself says to tell or remind the owner of "
            "something of his, tell him that yourself, in your own words, addressed to him. " + REMINDER_SCOPE_RULE
        )
    else:
        instruction = (
            "Nobody prompted you for this -- it's a self-scheduled follow-up, acting on your own initiative. Act "
            "on it now. Don't narrate what you're doing while you work (no step-by-step \"now checking X\" "
            "commentary) -- when you're actually done, tell the user the outcome/result directly, in one clear "
            "message that begins by saying what you are reminding them of. " + REMINDER_SCOPE_RULE
        )
    # Nobody's message is behind this turn: for the memory service's money
    # rules it is a turn of its own (memory_turns.py).
    memory_turns.start_service_turn(pseudo.tab_id)
    # So check_background_relay_worth (deliver_relayed_reply) can judge the
    # eventual result against what was actually asked, not in isolation.
    pseudo_tab.set_pseudo_turn_task(pseudo.tab_id, reminder.get("note"))
    if event_type == "user":
        pseudo_tab.set_pseudo_turn_always_relay(pseudo.tab_id)
        if not reminder.get("cron"):  # a recurring chore (the mail report) may rightly have nothing to say
            pseudo_tab.set_pseudo_turn_reminder(pseudo.tab_id, str(reminder.get("note") or ""))
    # A firing resumed after a restart (scheduler_plugin.set_reminder_awaiting_retry):
    # its dueAtIso has already moved on to the next time, so it is named by
    # when the usage cap interrupted it instead.
    when = (
        f"a firing interrupted at {reminder['awaitingRetry']} (a usage cap, or Caroline restarting in the middle of it), resumed now"
        if reminder.get("awaitingRetry") else f"you scheduled this for {reminder.get('dueAtIso')}"
    )
    last_report = reminder.get("lastReport") or {}
    previous = (
        f"\n\nWhat you reported for this reminder last time ({last_report.get('atIso')}) -- for telling what is new "
        f"since then; check everything fresh, as of now. Not new is no reason to leave out what is still waiting for the "
        f"owner's reaction (an important letter or message he has not answered): it goes in again, every time, until he "
        f"reacts (owner's order 2026-12-02):\n{last_report['text']}"
        if last_report.get("text") else ""
    )
    owner_dialogue = _owner_dialogue_for_reminder(real_tab_id) if event_type == "user" else ""
    # Important messages the owner has not reacted to go into every report (owner's order 2026-12-02).
    waiting_messages = REMINDER_PRECEDENCE_RULE if event_type == "user" else ""
    if event_type == "user" and reminder.get("cron"):
        from app import message_reports
        try:
            waiting_messages += message_reports.report_block(WORKSPACE_DIR)
        except Exception as exc:  # noqa: BLE001 -- the report still runs
            log_event("engine", "reminder_waiting_messages_failed", error=str(exc)[:200])
    worked_meanwhile = (
        "\n\nWhile this came due, your conversation with the owner was itself working, very likely on this same thing. "
        "First see in that dialogue and in the real state what is already done; do only what is still left, never a "
        "step twice. If nothing is left, answer [[NO_UPDATE]]."
        if reminder.get("id") in _DEFERRED_WHILE_TAB_WORKED else ""
    )
    if event_type == "user" and not reminder.get("cron"):
        # Her one-off return to a task (a promise to come back, a check she set) is pushed on like any other work: the turn
        # is checked when it ends, against the reminder's note. Unchecked, a firing that hit one failed call wrote a report
        # and stopped (2026-12-25, live, tab 2: her 20:44 return to the Play Console release reported instead of releasing).
        # Checked as an owner's request is, whatever the turn said: a bare [[NO_UPDATE]] went unchecked (2026-12-27).
        pseudo.post_turn_reminder_task = str(reminder.get("note") or "")
        pseudo._check_turn_as_task = True
    delivered = pseudo.inject_proactive(
        f"{_rules_first()}⏰ Reminder due ({when}): {reminder.get('note')}{previous}{owner_dialogue}{waiting_messages}{worked_meanwhile}\n\n{instruction}",
        suppress_narration=True,
    )
    if delivered:
        _DEFERRED_WHILE_TAB_WORKED.discard(reminder.get("id"))
        log_event("engine", "reminder_delivered", reminder_id=reminder.get("id"))
        # Marked as running until its reply gets through (pseudo_tab clears the mark then): a restart, an update or a
        # crash in the middle of the turn no longer loses the firing -- the next start runs it once more (2026-12-02,
        # the 16:00 mail report was cut off by an install and never came; only a usage-cap wait was resumed before).
        if event_type == "user" and reminder.get("id"):
            from app.plugins.scheduler_plugin import mark_reminder_running
            mark_reminder_running(str(reminder["id"]))
    return delivered


MATTER_QUESTIONS_ID = "matter-questions"


def _ask_about_matters() -> None:
    """The owner's matters she has to ask him about now -- whether one with no grounds matters to him at all (once),
    whether a date he never confirmed is right (once a day, every two hours when near) -- in one message of hers, at a
    quiet moment (owner's orders 2026-12-27, app/matters.py). Marked asked once the turn is on its way."""
    from app import matters

    now = datetime.now().astimezone()
    items = matters.open_items(WORKSPACE_DIR, now)
    if not items:
        return
    asking = {"id": MATTER_QUESTIONS_ID, "note": matters.questions_note(items), "dueAtIso": now.isoformat(),
              "eventType": "user", "priority": "background", "tabId": PRIMARY_TAB_ID, "whose": "caroline"}
    if _on_reminder_due(asking):
        matters.mark_asked(WORKSPACE_DIR, items, now)
        log_event("engine", "matter_questions_asked", refs=[i["ref"] for i in items])


def _inject_companion_message(tab_id: str, text: str, attachments: list[dict[str, Any]] | None = None) -> bool:
    """Callback for companion_api.start_companion_inbox_loop: inject a
    phone-originated message (text and/or real attachment bytes -- per
    explicit instruction 2026-09-15, exact correspondence in both
    directions) into the named tab's live session, exactly as if the user
    had typed/attached it locally. Returns False (leave it in the phone
    inbox, retry next tick) if that tab has no live session right now."""
    session = sessions.get(tab_id)
    if session is None:
        return False
    # Exact mirror (explicit instruction, 2026-09-26): a phone message is an
    # ordinary user message -- no "[sent from their phone]" prefix, always
    # answered (is_real_user), and drawn as a normal user bubble on the
    # desktop too (chat.js's user_message_echo handler), so both screens show
    # the same conversation.
    atts = attachments or []
    asyncio.create_task(session.send({"type": "user_message_echo", "text": text, "attachments": atts}))
    session.submit_or_try_small_model(text, atts, False)
    return True


def _stop_from_companion(tab_id: str) -> None:
    """The phone's Stop button: the same stop as the desktop's own. The window is told too, so it drops its queued
    voice and speech exactly as after its own Stop (chat.js "companion_stop")."""
    session = sessions.get(tab_id)
    if session is None:
        return  # nothing running in that tab
    asyncio.create_task(session.send({"type": "companion_stop"}))
    session.stop()


def _inject_companion_restart_notice(tab_id: str, text: str, attachments: list[dict[str, Any]] | None = None) -> bool:
    """Callback for companion_api.resume_companion_operations ONLY -- a restart-recovery
    notice about an operation interrupted by the last backend restart is internal system
    context, never something the user actually said. Bug fix (2026-10-03), confirmed
    live: this used to reuse _inject_companion_message (meant for real phone-originated
    messages), which unconditionally sends a "user_message_echo" WS event regardless of
    is_real_user -- the notice was drawn as a genuine blue user bubble on the desktop,
    duplicated on top of that (one per interrupted operation). Routes through
    inject_proactive instead, the same path every OTHER restart-recovery nudge in this
    file already uses (see the pending-turn/pending-operations ones above) -- the model
    sees it, the user never sees a fake message appear to come from them."""
    session = sessions.get(tab_id)
    if session is None:
        return False
    return session.inject_proactive(text, attachments or [])


def _active_tab_ids() -> list[str]:
    """Callback for the same loop: every tab with a live session right
    now, so history sync (and the inbox drain) covers all of them, not
    just the primary one."""
    return list(sessions.keys())


def _companion_tab_status(tab_id: str) -> dict[str, str] | None:
    """Callback for the same loop: mirrors exactly what drives the desktop
    app's own lamp 1 / status-bar (chat_session.py's own
    _compute_public_status(), the same method _publish_status() calls
    before sending the {type:"status"} WS message) -- the phone gets the
    real backend-computed state, nothing re-derived client-side, per
    explicit instruction (2026-09-15)."""
    session = sessions.get(tab_id)
    if session is None:
        return None
    state, reason = session._compute_public_status()
    return {"state": state, "reason": reason}


def _companion_history_snapshot(tab_id: str) -> list[dict[str, Any]] | None:
    """Callback for the same loop: exactly what THIS tab's desktop chat
    window is showing (reported by chat.js via visible_transcript_set), or
    None if it hasn't reported yet (that tab is then not synced at all).
    Explicit instruction (2026-09-26): what the desktop doesn't show must
    not be mirrored to the phone -- so this no longer reads the raw model
    session file, which contains internal/synthetic turns and errors the
    UI deliberately never renders."""
    return load_visible_transcript(WORKSPACE_DIR, tab_id)


async def _tab_available(tab_id: str) -> dict[str, bool]:
    """Which modes a tab can be switched to on this machine (the tab menu's enabled items)."""
    # edition:cut claude-openai answer source (tab modes)
    eligible = await chat_mode_eligible(WORKSPACE_DIR, tab_id)
    resolved = await resolve_mode(WORKSPACE_DIR, tab_id)
    return {
        # a phone has no Claude Code (RoCat for Android, app/phone.py): the source is not offered there
        "claude": not ON_PHONE and resolved.chat_source in ("own-anthropic-oauth", "own-anthropic-key"),
        "sw": eligible,
        "openai": openai_available(WORKSPACE_DIR),
    }
    # edition:end
#ic|     return {"claude": False, "sw": True, "openai": False}


# tab -> (monotonic time, its available modes): asking costs a balance check, so it is asked again only after a refresh
# period of the machine's info or after a mode change
_available_cache: dict[str, tuple[float, dict[str, bool]]] = {}


async def _companion_tab_details(tab_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Callback for the companion loop: each tab's mode, available modes and lamp state, for machines/<this>/info."""
    from app.plugins.companion_api import TAB_LIST_REFRESH_S
    out: dict[str, dict[str, Any]] = {}
    for tab_id in tab_ids:
        cached = _available_cache.get(tab_id)
        if cached is None or time.monotonic() - cached[0] >= TAB_LIST_REFRESH_S:
            try:
                cached = (time.monotonic(), await _tab_available(tab_id))
            except Exception as exc:  # noqa: BLE001 -- the tab is still listed, with what was known
                log_event("engine", "tab_available_failed", tab_id=tab_id, error=str(exc)[:200])
                cached = cached or (time.monotonic(), {})
            _available_cache[tab_id] = cached
        status = _companion_tab_status(tab_id) or {"state": "ready", "reason": ""}
        out[tab_id] = {"mode": load_chat_mode(WORKSPACE_DIR, tab_id) or "claude", "available": cached[1], **status}
    return out


async def _companion_tab_command(tab_id: str, msg: dict[str, Any]) -> bool:
    """Callback for the companion loop: a command from another device (the phone, her on another machine) to one of
    this machine's tabs. Done here exactly as the tab's own menu does it; the window is told. False = try again."""
    op = msg.get("op")
    session = sessions.get(tab_id)
    if op == "mode":
        response = await handle_control_request({"op": "chat_mode_set", "tabId": tab_id, "mode": msg.get("mode")}, None, session)
        _available_cache.pop(tab_id, None)
        if not response.get("ok"):
            log_event("engine", "remote_mode_refused", tab_id=tab_id, mode=msg.get("mode"), why=response.get("stderr"))
        if session is not None:
            await session.send(await handle_control_request({"op": "chat_mode_get", "tabId": tab_id}, None, session))
        return True
    if op == "rename":
        if not companion_rename_tab(WORKSPACE_DIR, tab_id, str(msg.get("name") or "")):
            log_event("engine", "remote_rename_refused", tab_id=tab_id)
        return True
    if op == "clear":
        response = await handle_control_request({"op": "clear_tab", "tabId": tab_id}, None, session)
        if session is not None and response.get("ok"):
            await session.send({"type": "control_response", "op": "clear_tab", "ok": True})
        return True
    if op == "close":
        tabs = companion_tab_list(WORKSPACE_DIR)
        named = next((t for t in tabs if t["id"] == tab_id), None)
        if named is None or len(tabs) <= 1:
            log_event("engine", "remote_close_refused", tab_id=tab_id, tabs=len(tabs))   # a machine always keeps one tab
            return True
        response = await handle_control_request({"op": "close_tab", "tabId": tab_id, "name": named["name"]}, None, session)
        if not response.get("ok"):
            return False
        companion_remove_tab(WORKSPACE_DIR, tab_id)
        return True
    log_event("engine", "remote_command_unknown", tab_id=tab_id, op=str(op))
    return True


def _tabs_directory_event() -> dict[str, Any]:
    """This machine's tabs and the other machines' ones, for the tab strip (chrome://caroline) to draw."""
    return {"type": "tabs_directory", "local": companion_tab_list(WORKSPACE_DIR), "remote": remote_tabs.directory(),
            "seq": companion_tab_list_seq(WORKSPACE_DIR)}


def _publish_tabs_directory() -> None:
    """Sends the tab strip what changed (another machine's tabs, or this machine's after a command): through every chat
    window of this machine, which hands it to the page around it."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    event = _tabs_directory_event()
    for tab_id, session in list(sessions.items()):
        if tab_id.isdigit():
            loop.create_task(session.send(event))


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
async def _start_ratatosk_background_loops() -> None:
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
    # RoCat's own pages (her panel, her agents, the mail) let go when one stands (app/plugins/_rocat_tabs.py watch_own_pages).
    from app.plugins import _rocat_tabs
    asyncio.create_task(_rocat_tabs.watch_own_pages())
    # Logs the stack of whatever blocks this loop for more than 2 s (see app/loop_watchdog.py).
    from app import loop_watchdog
    loop_watchdog.start(asyncio.get_running_loop())
    # The one TLS context every httpx client shares, built off the loop (see app/http_tls.py).
    from app import http_tls
    asyncio.create_task(http_tls.warm_up())
    asyncio.create_task(_prune_redundant_archives_in_background())
    # Settings kept in Notes (app/settings_mirror.py): restored once there is a login, pushed when they change.
    asyncio.create_task(settings_mirror.run_forever(WORKSPACE_DIR))
    # The memory backup to Notes, by code, no model (app/vault_backup.py): restore after a login, then hourly.
    asyncio.create_task(vault_backup.run_forever(WORKSPACE_DIR))
    # The Ferret engine's skills, refreshed from the site at start and every hour (app/ferret_skills.py).
    from app import desktop_host, ferret_skills
    if desktop_host.is_desktop():
        asyncio.create_task(ferret_skills.run_forever(WORKSPACE_DIR))
    # The update client (app/update_service.py): looks for a signed release, downloads and verifies it; the platform installs it. CAROLINE_UPDATE_DISABLE=1: off.
    if os.environ.get("CAROLINE_UPDATE_DISABLE") != "1":
        asyncio.create_task(update_service.run_forever())
    # Agent Bus channel (akinakes): active only when BUS_URL and AGENT_UID are set. Role persona and the organization's
    # settings are applied first so the first task already runs as that agent.
    if akinakes_channel.load_config() is not None:
        akinakes_org_settings.apply_persona_from_env(WORKSPACE_DIR)
        try:
            await _akinakes_before_task()
        except Exception as exc:  # noqa: BLE001 -- applied again before every task
            log_event("engine", "akinakes_org_settings_startup_failed", error=str(exc))
        akinakes_channel.start_akinakes_channel(_inject_from_akinakes, _akinakes_before_task)
    # Akinakes agents (app/akinakes_agents.py): installs the one gate every background activity passes (the reliable
    # stop), carries the old standing agents over once, puts the tabs on the agent bus and resumes every agent from
    # where it was.
    from app import akinakes_agents
    akinakes_agents.start(sessions.get, lambda: list(sessions))
    # Everything else here is the secretary's work: messengers, reminders, mail, calendar, the phone. The Ferret programmer
    # (CAROLINE_FERRET_EDITOR) has none of it.
    # The server memory is shared by both: its save queue and topic cache run for each, in its own workspace.
    start_save_drain_loop()
    start_topic_prefetch_loop()
    if not tab_profile.process_is_constructor():
        await _start_secretary_background()


async def _start_secretary_background() -> None:
    start_delta_channel(_inject_from_delta_owner, _inject_delta_news, _ratatosk_stop_session)
    # Slack Socket Mode connection (docs/MESSENGER_INTEGRATIONS_PLAN.md,
    # 2026-10-06) -- a no-op loop (just rechecks every 30s) until
    # slack_set_tokens has actually been called once.
    start_slack_channel(WORKSPACE_DIR, _inject_from_slack)
    start_telegram_channel(WORKSPACE_DIR, _inject_from_telegram)
    start_discord_channel(WORKSPACE_DIR, _inject_from_discord)
    start_whatsapp_channel(WORKSPACE_DIR, _inject_from_whatsapp)
    start_messenger_channel(WORKSPACE_DIR, _inject_from_messenger)
    web_service_channel.start_service_channels(WORKSPACE_DIR, _inject_from_messenger)   # Facebook, LinkedIn
    start_signal_channel(WORKSPACE_DIR, _inject_from_signal)
    # Checked every 20s (plus once immediately, catching anything that came
    # due while the app was closed); a reminder is only marked fired once
    # it's actually been injected into a live session (see _on_reminder_due).
    start_due_check_loop(_on_reminder_due, on_questions=_ask_about_matters)
    asyncio.create_task(_migrate_past_instructions())
    # The sw cascade's tier statistics: merged into the account's Notes hourly (app/sw_tier_stats.py).
    start_tier_stats_sync_loop(WORKSPACE_DIR)
    # The account's other devices (the Android companion, her on other machines): drain what they sent from
    # machines/<this>/tabs/<tabId>/inbox into live sessions (messages, Stop, commands), publish this machine's tabs
    # (machines/<this>/info) and mirror what each window shows (machines/<this>/tabs/<tabId>/history_v2). No-op while
    # not logged into SW. The other machines' tabs are read by remote_tabs (app/remote_tabs.py).
    start_companion_inbox_loop(
        WORKSPACE_DIR, _active_tab_ids, _inject_companion_message, _companion_history_snapshot,
        _companion_tab_details, _stop_from_companion, _companion_tab_command,
    )
    remote_tabs.on_change(_publish_tabs_directory)
    companion_tab_list_changed(_publish_tabs_directory)
    remote_tabs.start_refresh_loop(WORKSPACE_DIR, COMPANION_INBOX_INTERVAL_S, is_logged_in)
    # Independent background loop keeping Caroline's own local copy of the
    # phone's SMS fresh (companion_sms_store.py) -- per explicit
    # instruction (2026-09-25), a phone isn't reliably reachable the way an
    # IMAP server is, so companion_list_sms_threads/companion_read_sms_
    # thread never talk to the phone live; this is what actually keeps
    # their data current. Separate loop, separate cadence (3 minutes, not
    # 3 seconds) -- see companion_api.py's own SMS-sync header comment for
    # why it must not share the inbox loop's tick.
    start_sms_sync_loop(WORKSPACE_DIR, on_new_sms=_inject_messenger_proactive)   # texts to the owner's phone
    # The connected calendars: reminders, the morning digest, added/moved/cancelled events (2026-12-02).
    from app import calendar_watch

    def _tell_owner(note: str) -> None:
        primary = primary_session()
        if primary is not None:
            primary.inject_proactive(note)

    calendar_watch.start_calendar_watch(WORKSPACE_DIR, _tell_owner, ready=lambda: primary_session() is not None)
    # Every mailbox with a role: important letters told as they arrive (2026-12-02).
    from app import mail_watch
    mail_watch.start_mail_watch(WORKSPACE_DIR, _tell_owner, ready=lambda: primary_session() is not None)
    # Same reasoning, same cadence, for the phone's contacts -- per explicit
    # instruction (2026-10-07): a per-tool-call save into working_memory
    # only fires if/when the model happens to call that tool, which,
    # confirmed live, had never actually happened in this workspace's whole
    # history. This keeps companion_search_contacts_local's local copy
    # fresh automatically, independent of any tool call.
    start_contacts_sync_loop(WORKSPACE_DIR)
    # RoCat on a phone: this phone answers the companion_* commands of the person's computer (app/plugins/_phone_bridge.py)
    from app.plugins._phone_bridge import start_phone_responder  # noqa: PLC0415

    start_phone_responder(WORKSPACE_DIR)
    # Resume any companion operation (SMS send, sms/contacts lookup) that
    # was still in flight when the backend last went down -- see
    # companion_api.py's own module docstring for the never-gives-up
    # protocol this is completing the restart-survival half of.
    await resume_companion_operations(WORKSPACE_DIR, _inject_companion_restart_notice)


async def _migrate_past_instructions() -> None:
    """Once per installation: the rules the user gave before they were being kept (app/instruction_capture.py).
    Waits for a signed-in user with a chat window, and tries again until it has succeeded."""
    from app import instruction_capture
    from app.login_api import is_logged_in

    while True:
        await asyncio.sleep(30)
        if is_logged_in():
            try:
                decided = await instruction_capture.reconcile_notify(WORKSPACE_DIR)
                log_event("engine", "instruction_notify_reconciled", decided=decided)
                break
            except Exception as exc:  # noqa: BLE001
                log_event("engine", "instruction_notify_reconcile_failed", error=f"{type(exc).__name__}: {exc}"[:300])
                await asyncio.sleep(600)
    while instruction_capture.migration_pending(WORKSPACE_DIR):
        await asyncio.sleep(60)
        session = primary_session()
        if session is None or not is_logged_in():
            continue
        try:
            found = await instruction_capture.migrate(WORKSPACE_DIR)
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "instruction_migration_failed", error=f"{type(exc).__name__}: {exc}"[:300])
            found = None
        if found is None:
            await asyncio.sleep(600)
        elif found:
            await session.check_reminders_against(found)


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
    # Streamed from disk with Range requests (2026-12-29): a video shown in the chat or in a RoCat tab seeks without
    # being read whole into memory first.
    if download:
        return FileResponse(file_path, media_type=mime or "application/octet-stream", filename=file_path.name)
    return FileResponse(file_path, media_type=mime or "application/octet-stream")


app.include_router(mail_router)          # RoCat's mail page, forwarded by rocatd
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


# ---- her visual mode as a service (app/visual_service.py): the clips are made here, the browser (RoCat) plays them -----------------------------
@app.middleware("http")
async def _visual_cors(request: Request, call_next):
    """The pages of the host (chrome://caroline) are another origin than this port: the visual routes answer the preflight and carry
    Access-Control-Allow-Origin for exactly the origins the host allowed (CAROLINE_ALLOWED_ORIGINS) and the shell's own, never a wildcard."""
    if not request.url.path.startswith(("/api/visual/", "/api/settings/hotkeys")):
        return await call_next(request)
    origin = request.headers.get("origin")
    ok = bool(origin) and not is_cross_origin_browser_request(origin, PORT)
    headers = {"Access-Control-Allow-Origin": origin, "Vary": "Origin", "Access-Control-Allow-Headers": "Content-Type",
               "Access-Control-Allow-Methods": "GET, POST, OPTIONS"} if ok else {}
    if request.method == "OPTIONS":
        return Response(status_code=204 if ok else 403, headers=headers)
    response = await call_next(request)
    response.headers.update(headers)
    return response


@app.post("/api/visual/config")
async def post_visual_config(body: dict[str, Any]) -> JSONResponse:
    """{modelPath}: warm the model (None or empty: visual mode is off)."""
    return JSONResponse(await visual_service.service.configure(body.get("modelPath")))


@app.post("/api/visual/render")
async def post_visual_render(body: dict[str, Any]) -> JSONResponse:
    """{requestId, audioBase64} -> {ok, clipUrl} (VP9 + alpha .webm served by GET /api/visual/clip/<name>) or {ok: false, error}."""
    return JSONResponse(await visual_service.service.render(str(body.get("requestId") or ""), str(body.get("audioBase64") or "")))


@app.get("/api/visual/clip/{name}")
async def get_visual_clip(name: str) -> Response:
    path = visual_service.service.clip_path(name)
    if path is None:
        return JSONResponse({"ok": False, "error": "no such clip"}, status_code=404)
    return FileResponse(path, media_type="video/webm")


@app.get("/api/visual/rest.png")
async def get_visual_rest() -> Response:
    path = visual_service.service.rest_path()
    if path is None:
        return JSONResponse({"ok": False, "error": "the model is not warm"}, status_code=404)
    return FileResponse(path, media_type="image/png")


@app.post("/api/visual/model_download")
async def post_visual_model_download(body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(await visual_service.service.start_download(str(body.get("modelName") or ""), str(body.get("url") or ""), body.get("shaUrl")))


@app.get("/api/visual/model_download")
async def get_visual_model_download(name: str) -> JSONResponse:
    return JSONResponse(visual_service.service.download_status(name))


_HOTKEY_KEYS = {"modifiers": "hotkeys.modifiers", "virtualKey": "hotkeys.virtual_key",
                "voiceModifiers": "hotkeys.voice_modifiers", "voiceVirtualKey": "hotkeys.voice_virtual_key"}


def _hotkeys_body() -> dict[str, Any]:
    from app import owner_settings
    from app.workspace_dir import hosted

    return {**{name: owner_settings.get(WORKSPACE_DIR, key) for name, key in _HOTKEY_KEYS.items()}, "hosted": hosted()}


@app.get("/api/settings/hotkeys")
async def get_hotkeys() -> JSONResponse:
    """Her global hotkeys, for the host that registers them (RoCat): {modifiers, virtualKey, voiceModifiers, voiceVirtualKey}
    (modifiers Alt=1, Ctrl=2, Shift=4, Win=8; keys are Windows VK codes; default Ctrl+Alt+C and Ctrl+Shift+C). `hosted` tells the chat
    whether a host uses them. Kept in her workspace settings, never in the standalone shell's %APPDATA% file."""
    return JSONResponse(_hotkeys_body())


@app.post("/api/settings/hotkeys")
async def post_hotkeys(body: dict[str, Any]) -> JSONResponse:
    """Any of the four fields; a bad value changes nothing."""
    from app import owner_settings

    changes = {_HOTKEY_KEYS[k]: v for k, v in body.items() if k in _HOTKEY_KEYS}
    try:
        for key, value in changes.items():
            owner_settings.SETTINGS[key].parse(value)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    for key, value in changes.items():
        owner_settings.set_value(WORKSPACE_DIR, key, value)
    return JSONResponse({"ok": True, **_hotkeys_body()})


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


# --- REST endpoints: phone-companion data, direct (no chat/model involved) --
# Added 2026-10-04, per explicit instruction ("запрашивать все данные с
# телефона не из чата"): the same underlying functions companion_plugin.py's
# tools wrap for the model (companion_api.py / companion_sms_store.py), but
# called directly here -- no ChatSession, no tool-calling turn, no model
# involved at all. Read-only (device list, SMS, contacts, phone-side logs);
# the companion's WRITE actions (sending a real SMS, saving a real contact)
# are deliberately not exposed this way -- those stay behind the chat/model
# path, which is where a judgment call about actually DOING something real
# on the user's behalf belongs. Loopback-only (see uvicorn.run's own
# host="127.0.0.1" below), same trust boundary as /api/local-file.
#
# A synthetic tab_id ("api") is used for the live (two-phase) operations'
# own local journaling -- if the backend restarts mid-request, the eventual
# result has nowhere real to be delivered (no chat tab to inject a proactive
# message into), same outcome as if the caller had simply timed out.
_COMPANION_API_TAB_ID = "api"


def _companion_device_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, NoPairedDeviceError):
        return JSONResponse({"ok": False, "error": "No phone is currently paired to this account."}, status_code=404)
    numbers = [d.get("phoneNumber") or "(number not set)" for d in getattr(exc, "devices", [])]
    if isinstance(exc, AmbiguousDeviceError):
        return JSONResponse({"ok": False, "error": f"More than one phone is paired ({', '.join(numbers)}) -- pass fromNumber."}, status_code=409)
    if isinstance(exc, UnknownDeviceError):
        return JSONResponse({"ok": False, "error": f"'{exc.phone_number}' doesn't match any paired phone. Paired numbers: {', '.join(numbers) or '(none)'}."}, status_code=404)
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)


@app.get("/api/companion/devices")
async def get_companion_devices() -> JSONResponse:
    return JSONResponse({"ok": True, "devices": await companion_list_devices()})


@app.get("/api/companion/sms/threads")
async def get_companion_sms_threads(fromNumber: str | None = None, unreadOnly: bool = False) -> JSONResponse:
    """Caroline's own local copy (kept fresh by start_sms_sync_loop) -- instant, no phone round trip."""
    store = companion_load_sms_store(WORKSPACE_DIR)
    if fromNumber:
        try:
            device = await companion_resolve_device(fromNumber)
        except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
            return _companion_device_error(exc)
        sim = device.get("sim")   # one SIM of a phone with two (2026-12-17)
        threads = companion_list_threads(store, device["deviceId"], unread_only=unreadOnly, sub_id=sim.get("subId") if sim else None)
        synced = companion_last_synced_at(store, device["deviceId"])
    else:
        threads = companion_list_all_threads(store, unread_only=unreadOnly)
        synced = companion_last_synced_at(store)
    return JSONResponse({"ok": True, "lastSyncedAt": synced, "threads": threads})


@app.get("/api/companion/sms/thread/{thread_id}")
async def get_companion_sms_thread(thread_id: str) -> JSONResponse:
    store = companion_load_sms_store(WORKSPACE_DIR)
    messages = companion_list_messages(store, thread_id)
    if messages is None:
        return JSONResponse({"ok": False, "error": f'No SMS thread found for "{thread_id}".'}, status_code=404)
    return JSONResponse({"ok": True, "lastSyncedAt": companion_last_synced_at(store), "messages": messages})


@app.get("/api/companion/sms/search")
async def get_companion_sms_search(query: str | None = None, address: str | None = None, limit: int = 50, fromNumber: str | None = None) -> JSONResponse:
    """LIVE query straight to the phone's real SMS table (not the local copy) -- can take a while (a real phone round trip)."""
    payload = {"op": "search", "limit": max(1, min(limit, 200))}
    if query:
        payload["query"] = query
    if address:
        payload["address"] = address
    try:
        result = await device_or_all_request(WORKSPACE_DIR, _COMPANION_API_TAB_ID, "sms_query", fromNumber, payload)
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError, PhoneUnreachableError) as exc:
        return _companion_device_error(exc)
    return JSONResponse({"ok": True, "messages": result})


@app.get("/api/companion/contacts")
async def get_companion_contacts(fromNumber: str | None = None) -> JSONResponse:
    """LIVE query to the phone's address book."""
    try:
        result = await device_or_all_request(WORKSPACE_DIR, _COMPANION_API_TAB_ID, "contacts", fromNumber, {"op": "list"})
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError, PhoneUnreachableError) as exc:
        return _companion_device_error(exc)
    return JSONResponse({"ok": True, "contacts": result})


@app.get("/api/companion/contacts/search")
async def get_companion_contacts_search(query: str, fromNumber: str | None = None) -> JSONResponse:
    try:
        result = await device_or_all_request(WORKSPACE_DIR, _COMPANION_API_TAB_ID, "contacts", fromNumber, {"op": "search", "query": query})
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError, PhoneUnreachableError) as exc:
        return _companion_device_error(exc)
    return JSONResponse({"ok": True, "contacts": result})


@app.get("/api/companion/logs")
async def get_companion_logs(fromNumber: str | None = None, maxChars: int | None = None) -> JSONResponse:
    """Tail of the companion app's OWN on-device log -- for debugging the
    companion feature itself (a stuck/failed SMS send, device pairing
    confusion, ...), straight from a shell/script, no chat turn needed.
    Always a single named-or-only device, never an all-phones merge (logs
    don't merge meaningfully), same as companion_plugin.py's own
    companion_get_logs tool."""
    try:
        device = await companion_resolve_device(fromNumber)
    except (AmbiguousDeviceError, UnknownDeviceError, NoPairedDeviceError) as exc:
        return _companion_device_error(exc)
    payload = {"op": "tail", "maxChars": int(maxChars)} if maxChars else {"op": "tail"}
    try:
        result = await companion_request_response(WORKSPACE_DIR, _COMPANION_API_TAB_ID, device["deviceId"], "logs", payload, None)
    except PhoneUnreachableError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=504)
    if not isinstance(result, dict) or not result.get("ok"):
        error = result.get("error") if isinstance(result, dict) else str(result)
        return JSONResponse({"ok": False, "error": error or "unknown error"}, status_code=502)
    return JSONResponse({"ok": True, "phoneNumber": device.get("phoneNumber"), "log": result.get("log") or "", "truncated": bool(result.get("truncated"))})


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
# --- the start-up wizard (app/wizard.py; page app/assets/wizard.html) -----------
# The owner's calendar page (/calendar) and its API (2026-12-09): app/user_calendar_api.py.
from app.user_calendar_api import router as _user_calendar_router
app.include_router(_user_calendar_router)


# Served by the backend itself so the page and its API share one origin -- the shells only open
# http://127.0.0.1:<port>/wizard in a window of their own.

_WIZARD_PAGE = Path(__file__).parent / "assets" / "wizard.html"


@app.get("/wizard")
async def get_wizard_page() -> Response:
    try:
        html = _WIZARD_PAGE.read_text(encoding="utf-8")
    except OSError:
        return Response("wizard page missing", status_code=404, media_type="text/plain")
    return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})


@app.get("/api/wizard/state")
async def get_wizard_state() -> JSONResponse:
    return JSONResponse(await wizard.get_state(WORKSPACE_DIR))


class WizardLoginBody(BaseModel):
    email: str
    password: str
    isRegister: bool = False


@app.post("/api/wizard/login")
async def post_wizard_login(body: WizardLoginBody) -> JSONResponse:
    return JSONResponse(await wizard.login(WORKSPACE_DIR, body.email, body.password, body.isRegister))


# edition:cut claude-openai answer source (rest)
@app.post("/api/wizard/claude-login")
async def post_wizard_claude_login() -> JSONResponse:
    return JSONResponse(await wizard.start_claude_login(WORKSPACE_DIR))


@app.post("/api/wizard/openai-login")
async def post_wizard_openai_login() -> JSONResponse:
    return await _control_json("openai_login", PRIMARY_TAB_ID, {"method": "chatgpt"})


# edition:end
class WizardMailboxRemoveBody(BaseModel):
    address: str


@app.post("/api/wizard/mailbox/remove")
async def post_wizard_mailbox_remove(body: WizardMailboxRemoveBody) -> JSONResponse:
    return JSONResponse(await wizard.remove_mailbox(WORKSPACE_DIR, body.address))


class WizardAnswerBody(BaseModel):
    field: str
    value: Any = None


@app.post("/api/wizard/answer")
async def post_wizard_answer(body: WizardAnswerBody) -> JSONResponse:
    return JSONResponse(wizard.answer(WORKSPACE_DIR, body.field, body.value))


class WizardMailboxBody(BaseModel):
    address: str
    password: str
    role: str
    imapHost: str
    imapPort: int | None = None
    smtpHost: str | None = None
    smtpPort: int | None = None


@app.post("/api/wizard/mailbox")
async def post_wizard_mailbox(body: WizardMailboxBody) -> JSONResponse:
    return JSONResponse(await wizard.save_mailbox(WORKSPACE_DIR, body.model_dump()))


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


async def _notify_owner_ratatosk_turn_had_no_reply(missing_group_ids: list[str]) -> None:
    """Sends the "couldn't reply" notice to each Delta Chat chat that had a new message this turn but never got a
    delta_send_message reply."""
    try:
        if not missing_group_ids:
            return
        notice = (
            "⚠️ I couldn't properly answer the previous message (a failure or a usage limit) -- please write "
            "again if it still matters."
        )
        # English like every text in the code, translated into the owner's language for sending.
        try:
            from app.plugins.voice_api import translate_text
            primary = primary_session()
            language = current_language_name(primary.tab_id) if primary else None
            if language:
                notice = await translate_text(notice, language) or notice
        except Exception as exc:  # noqa: BLE001 -- an untranslated notice is still better than none
            log_event("engine", "ratatosk_failure_notice_translate_failed", error=str(exc))
        for chat in missing_group_ids:
            await delta_chat.ask("self", "send", {"chat": int(chat), "text": notice})
        log_event("engine", "ratatosk_no_reply_notice_sent", group_ids=missing_group_ids)
    except Exception as exc:
        log_event("engine", "notify_owner_ratatosk_turn_had_no_reply_failed", error=str(exc))


async def _ratatosk_session_send(event: dict[str, Any]) -> None:
    """`send` for the headless ratatosk session -- there's no chat window to
    render this conversation in (deliberately headless, not a 6th tab), so
    this just logs, plus tracks which groupIds actually got a
    ratatosk_send_message reply this turn."""
    log_event("engine", "ratatosk_session_event", event_type=event.get("type"))
    if event.get("type") != "sdk_message":
        return
    message = event.get("message") or {}
    if message.get("type") == "assistant":
        for block in (message.get("message") or {}).get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == "mcp__caroline-delta_chat__delta_send_message":
                group_id = str((block.get("input") or {}).get("chat") or "")
                if group_id:
                    _ratatosk_turn_replied_group_ids.add(group_id)
    elif message.get("type") == "result":
        # A reply to our OWN internal post-turn completion check (not a
        # genuine externally-triggered turn) legitimately doesn't call
        # ratatosk_send_message -- see this module's top-of-file comment,
        # bug 2. Skip the check entirely for that case.
        if event.get("wasInternalCheckReply"):
            return
        missing = [gid for gid in _ratatosk_turn_origin_group_ids if gid not in _ratatosk_turn_replied_group_ids]
        if missing or not _ratatosk_turn_origin_group_ids:
            asyncio.create_task(_notify_owner_ratatosk_turn_had_no_reply(missing))


async def get_or_create_ratatosk_session() -> ChatSession:
    global _ratatosk_session
    if _ratatosk_session is not None:
        return _ratatosk_session
    # headless=True (2026-10-13): no chat window ever renders this conversation
    # (see RATATOSK_TAB_ID's own comment) -- also fixes a dormant bug this flag
    # was introduced for: without it, a 2nd-consecutive permission-guard block
    # here would escalate to _send_permission_guard_direct_ask, which calls
    # self.send(...) straight into the void (_ratatosk_session_send only
    # watches for specific tool_use/result shapes, nothing renders an
    # "assistant" wire anywhere) -- the question could never reach anyone, and
    # the turn stayed stuck fully stopped. headless=True keeps it on the
    # ordinary note-to-the-model branch instead, same as the new background
    # session below.
    session = ChatSession(tab_id=RATATOSK_TAB_ID, workspace_dir=WORKSPACE_DIR, send=_ratatosk_session_send, headless=True)
    sessions[RATATOSK_TAB_ID] = session
    await session.start()
    _ratatosk_session = session
    return session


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


def akinakes_tab_id(chain_id: str) -> str:
    return f"{akinakes_channel.TAB_PREFIX}{chain_id}"


def _akinakes_session_send_for(chain_id: str) -> Callable[[dict[str, Any]], Awaitable[None]]:
    async def _send(event: dict[str, Any]) -> None:
        """`send` for one chain's headless session: nothing renders it. The only event that matters is a turn's
        `result`: if the chain has no published result by then, akinakes_channel publishes system.skill_blocked."""
        if event.get("type") != "sdk_message":
            return
        message = event.get("message") or {}
        said = str(message.get("result") or "")
        if message.get("type") == "result" and message.get("is_error") and CC_CLI_LIMIT_PATTERN.search(said):
            await akinakes_channel.on_usage_limit(chain_id, said)
            await akinakes_channel.on_turn_end(chain_id)
            session = sessions.get(akinakes_tab_id(chain_id))
            if session is not None:  # its retries every 90 s would answer nobody
                await akinakes_sessions.close(sessions, session)
            return
        if message.get("type") == "result" and not event.get("wasInternalCheckReply"):
            await akinakes_channel.on_turn_end(chain_id)
            _close_akinakes_session_later(akinakes_tab_id(chain_id))
    return _send


_akinakes_closers: dict[str, asyncio.Task] = {}


def _close_akinakes_session_later(tab_id: str) -> None:
    """A finished turn restarts the idle time of its chain's session (app/akinakes_sessions.py)."""
    session = sessions.get(tab_id)
    if session is None:
        return
    previous = _akinakes_closers.pop(tab_id, None)
    if previous is not None:
        previous.cancel()
    _akinakes_closers[tab_id] = asyncio.create_task(akinakes_sessions.close_when_idle(sessions, session))


async def get_or_create_akinakes_session(chain_id: str) -> ChatSession:
    """One headless ChatSession per Agent Bus chainId, all sharing this agent's workspace (and so its memory).
    Closed when idle (app/akinakes_sessions.py); a later message of the same chain continues the same conversation."""
    tab_id = akinakes_tab_id(chain_id)
    existing = sessions.get(tab_id)
    if existing is not None and not existing.ended:
        return existing
    if not has_chat_mode(WORKSPACE_DIR, tab_id):
        save_chat_mode(WORKSPACE_DIR, tab_id, akinakes_channel.chat_mode())
    session = ChatSession(tab_id=tab_id, workspace_dir=WORKSPACE_DIR, send=_akinakes_session_send_for(chain_id), headless=True)
    session.proactive_turns_are_tasks = True
    sessions[tab_id] = session
    await session.start()
    return session


def _inject_from_akinakes(chain_id: str, text: str, request_text: str | None = None, relay: bool = False) -> None:
    async def _do() -> None:
        closer = _akinakes_closers.pop(akinakes_tab_id(chain_id), None)
        if closer is not None:
            closer.cancel()
        session = await get_or_create_akinakes_session(chain_id)
        session.inject_proactive(text, request_text=request_text, relay=relay)

    asyncio.create_task(_do())


async def _akinakes_before_task() -> None:
    await akinakes_org_settings.apply_org_settings(WORKSPACE_DIR)


def _inject_from_delta_owner(text: str, chats: list[int]) -> None:
    """The owner's word to her, written to her Delta Chat address."""
    _ratatosk_turn_origin_group_ids.clear()
    _ratatosk_turn_origin_group_ids.extend(str(c) for c in chats)
    _ratatosk_turn_replied_group_ids.clear()

    async def _do() -> None:
        session = await get_or_create_ratatosk_session()
        session.inject_proactive(text)

    asyncio.create_task(_do())


def _inject_delta_news(text: str) -> None:
    """What came in Delta Chat that is not the owner's word to her: she is told of it. Kept apart from the reply
    tracking of the owner's turns."""
    def deliver(note: str) -> None:
        async def _do() -> None:
            session = await get_or_create_ratatosk_session()
            session.inject_proactive(note)

        asyncio.create_task(_do())

    notification_policy.route(WORKSPACE_DIR, text, deliver, deliver, service="delta")


def _inject_from_slack(text: str) -> None:
    """Callback for slack_channel.start_slack_channel -- a new Slack DM/
    mention is surfaced the same way a background operation's completion
    already is elsewhere (see visual_model_download_done's own
    primary_session().inject_proactive() call): into the PRIMARY tab, not
    a dedicated headless session like Ratatosk's owner channel (Slack has
    no multi-group bot-identity concept to justify that extra session --
    it's the user's own single account, closer to the SMS companion's
    shape than to Ratatosk's)."""
    _inject_messenger_proactive(text)


def _inject_from_telegram(text: str) -> None:
    """Same shape as _inject_from_slack above, for Telegram."""
    _inject_messenger_proactive(text)


def _inject_from_discord(text: str) -> None:
    """Same shape as _inject_from_slack above, for Discord."""
    _inject_messenger_proactive(text)


def _inject_from_whatsapp(text: str) -> None:
    """Same shape as _inject_from_slack above, for WhatsApp."""
    _inject_messenger_proactive(text)


def _inject_from_messenger(text: str) -> None:
    """Same shape as _inject_from_slack above, for Facebook Messenger."""
    _inject_messenger_proactive(text)


def _inject_from_signal(text: str) -> None:
    """Same shape as _inject_from_slack above, for Signal."""
    _inject_messenger_proactive(text)


# A note about a message in Caroline's OWN account (not the owner's) says so in these words (the channels' own text).
_OWN_ACCOUNT_MARKERS = ("Caroline's own separate", "separate Discord bot account, not the user's")
OWN_CHAT_INSTRUCTION = (
    "\n\nThis is Caroline's own chat: answer the correspondent yourself, right now, with the send tool of this account, "
    "as Caroline. This session starts with nothing of the conversation but this one message: before you answer, read "
    "the recent messages of this chat with this account's own tools, and what the owner told you about this person or "
    "matter (memory, your dialogue with him), so the answer carries the conversation on (2026-12-02). Do not wait for the owner and do not ask him unless the matter truly needs his decision. Then report "
    "to the owner in ONE short line: who wrote, what about, and what you answered (or what you need from him)."
)


def is_own_account_note(text: str) -> bool:
    return any(marker in text for marker in _OWN_ACCOUNT_MARKERS)


async def _answer_own_chat_in_background(primary: "ChatSession", text: str) -> None:
    """Owner's order (2026-11-20): a message in Caroline's OWN chats is answered at once, not queued behind whatever the
    owner's conversation is doing. It runs in a background session of its own (app/pseudo_tab.py); only its one-line
    report reaches the owner's window. Any failure falls back to the old path (the owner's session)."""
    import hashlib

    try:
        pseudo = await pseudo_tab.get_or_create_pseudo_session(
            primary.tab_id, "ownchat-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:12], sessions.get)
        pseudo_tab.set_pseudo_turn_task(pseudo.tab_id, "Answer a message in your own chat, then report to the owner in one line")
        pseudo_tab.set_pseudo_turn_always_relay(pseudo.tab_id)
        if pseudo.inject_proactive(text + OWN_CHAT_INSTRUCTION, suppress_narration=True):
            log_event("engine", "own_chat_background_answer", tab_id=primary.tab_id, pseudo_id=pseudo.tab_id)
            return
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "own_chat_background_failed", tab_id=primary.tab_id, error=str(exc)[:200], error_type=type(exc).__name__)
    primary.inject_proactive(text)


def _inject_messenger_proactive(text: str) -> None:
    """Every messenger's notes pass the user's notification policy here (app/notification_policy.py)."""
    primary = primary_session()
    if primary is None:
        return
    notification_policy.route(
        WORKSPACE_DIR, text, primary.inject_proactive,
        lambda note: asyncio.create_task(_answer_own_chat_in_background(primary, note)),
    )


def _ratatosk_stop_session() -> bool:
    """Stops whatever the headless Ratatosk session is currently doing.
    ChatSession.stop() itself has no WS dependency at all (see its own
    implementation) -- the actual bug (2026-09-23, per explicit
    instruction: "Кэролайн, запущенную через рататоск, невозможно
    остановить") was that nothing reachable from OUTSIDE a live desktop-app
    WS connection ever called it for this specific session. Two reachable
    triggers now share this one function: the Settings-UI "Stop" button
    (ratatosk_stop_session control op, over the SAME WS a desktop tab
    already has open) and the "/stop" chat-command (ratatosk_channel.py),
    reachable from wherever Ratatosk itself is reachable -- e.g. the
    owner's phone, with no desktop app or WS connection needed at all.
    Returns whether there was actually anything running to stop."""
    if _ratatosk_session is None or not _ratatosk_session.turn_pending:
        return False
    _ratatosk_session.stop()
    return True

    asyncio.create_task(_do())


# Control ops that change a setting kept in the workspace: after one of them succeeds the settings mirror
# (settings_mirror.py) writes the change to Notes, so a reinstall picks it up.
_SETTINGS_OPS = frozenset({
    "persona_set", "persona_reset", "continuous_dialogue_set", "visual_mode_set", "local_stt_set",
    # edition:cut claude-openai answer source
    "chat_mode_set", "model_override_set", "openai_key_set", "own_anthropic_key_set",
    "ratatosk_own_account_register", "openai_login", "auth_login",
    # edition:end
    #ic| "ratatosk_own_account_register",
})


async def handle_control_request(
    parsed: dict[str, Any],
    send: Any = None,
    session: ChatSession | None = None,
) -> dict[str, Any]:
    response = await _handle_control_request_inner(parsed, send, session)
    if parsed.get("op") in _SETTINGS_OPS and response.get("ok"):
        settings_mirror.schedule_push(WORKSPACE_DIR)
    return response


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
    if op == "speech_state":
        # chat.js's speech queue started an item or ran dry (2026-10-09) -- paces voice
        # narration, see ChatSession.on_client_speech_state. No reply payload needed.
        if session is not None:
            session.on_client_speech_state(bool(parsed.get("speaking")))
            from app import speech_volume

            await speech_volume.speech_state(str(getattr(session, "tab_id", "") or ""), bool(parsed.get("speaking")))
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "visible_transcript_set":
        entries = parsed.get("entries")
        if isinstance(entries, list) and session is not None:
            transcript_journal.append_entries(WORKSPACE_DIR, session.tab_id, entries)
            save_visible_transcript(WORKSPACE_DIR, session.tab_id, entries)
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
        tabs = parsed.get("tabs")
        if isinstance(tabs, list):
            # Only records the desired list; companion_api's inbox loop
            # publishes it and keeps retrying until SW is reachable.
            seq = parsed.get("seq")
            companion_request_tab_list(WORKSPACE_DIR, tabs, seq if isinstance(seq, int) and not isinstance(seq, bool) else None)
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
    if op == "tabs_directory_get":
        # The tab strip (chrome://caroline) at its start: this machine's tabs as the backend holds them (changed from another
        # device too) and the other machines' (app/remote_tabs.py). Later changes come as {"type": "tabs_directory"}.
        event = _tabs_directory_event()
        return {"type": "control_response", "op": op, "ok": True,
                "stdout": json.dumps({k: event[k] for k in ("local", "remote", "seq")}, ensure_ascii=False), "requestId": request_id}
    if op == "remote_tab_command":
        # The tab strip's menu on a remote tab: mode, rename, clear, close -- done by the machine the tab is on.
        cmd = parsed.get("command") if isinstance(parsed.get("command"), dict) else {}
        error = await remote_tabs.command(WORKSPACE_DIR, str(parsed.get("tabId") or ""), cmd)
        return {"type": "control_response", "op": op, "ok": error is None, **({"stderr": error} if error else {}), "requestId": request_id}
    if op == "stt":
        audio_b64 = parsed.get("audioBase64")
        fmt = parsed.get("format")
        if not audio_b64 or not fmt:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "stt requires audioBase64 and format", "requestId": request_id}
        log_event("engine", "stt_requested", request_id=request_id, format=fmt, audio_bytes=len(audio_b64))
        text = None
        if is_local_stt_enabled(WORKSPACE_DIR) and is_local_stt_available():
            try:
                text = await transcribe_local(audio_b64, fmt)
                log_event("engine", "local_stt_used", request_id=request_id)
            except Exception as exc:
                log_event("engine", "local_stt_failed_falling_back_to_cloud", request_id=request_id, error=str(exc))
        if text is None:
            try:
                text = await transcribe_audio(audio_b64, fmt, await _sw_session_or_none())
            except Exception as exc:
                log_event("engine", "stt_failed", request_id=request_id, error=str(exc))
                return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        # Learned per-user mishearings (2026-10-10) -- see stt_adaptation.py.
        text = apply_adaptation(WORKSPACE_DIR, text)
        # A pass for meaning and coherence (2026-10-11) -- see stt_sanity.py. What it
        # drops comes back as an empty transcript, which chat.js already ignores.
        language = current_language_name(session.tab_id) if session is not None else None
        dialogue: list[str] = []
        if session is not None:
            from app.chat_session import _read_recent_dialogue_lines

            dialogue = _read_recent_dialogue_lines(session.last_saved_session_id, session.tab_id, WORKSPACE_DIR, 4)

        async def _sanity_model(prompt: str) -> str:
            from app.small_model_engine import resolve_narration_prompt

            return await resolve_narration_prompt(prompt, model=STT_SANITY_MODEL, reasoning=STT_SANITY_REASONING)

        checked = await check_transcript(text, dialogue, language, _sanity_model)
        text = checked.text
        log_event("engine", "stt_done", request_id=request_id, text_len=len(text), sanity=checked.verdict, sanity_by=checked.by)
        return {"type": "control_response", "op": op, "ok": True, "stdout": text, "requestId": request_id}
    if op in ("agents_get", "agent_delete", "agent_correct", "stop_everything", "resume_everything"):
        # Agents and reminders, from the agents panel of the chat (app/akinakes_agents.py): the owner's own controls.
        from app import akinakes_agents
        try:
            if op == "agent_delete":
                target = str(parsed.get("id") or "")
                if akinakes_agents.is_agent_activity(target):
                    akinakes_agents.delete(target)
                else:
                    akinakes_agents.cancel_reminder_now(target)
            elif op == "agent_correct":
                akinakes_agents.correct(str(parsed.get("id") or ""), str(parsed.get("instruction") or ""))
            elif op == "stop_everything":
                akinakes_agents.stop_everything()
            elif op == "resume_everything":
                akinakes_agents.resume_everything()
        except ValueError as exc:
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        log_event("engine", "agents_control", op=op, id=parsed.get("id"))
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(akinakes_agents.overview_rows(), ensure_ascii=False), "requestId": request_id}
    if isinstance(op, str) and op.startswith("akinakes_"):
        # The Akinakes Agents page in Cat Tools (chrome://caroline/agents.html, wwwroot/agents.html): cards, one card
        # opened, and the owner's controls. There is no way to instruct an agent from the page: that goes through Caroline.
        from app import akinakes_agents
        agent_id = str(parsed.get("id") or "")
        try:
            if op == "akinakes_list":
                data: Any = akinakes_agents.rows()
            elif op == "akinakes_detail":
                data = akinakes_agents.detail(agent_id)
                if data is None:
                    raise ValueError(f"no agent {agent_id}")
            elif op == "akinakes_create":
                data = akinakes_agents.create(
                    str(parsed.get("name") or ""), str(parsed.get("purpose") or ""), description=str(parsed.get("description") or ""),
                    conditions=str(parsed.get("conditions") or ""), mode=str(parsed.get("mode") or "claude"),
                    idle_s=int(parsed.get("idleS") or akinakes_agents.DEFAULT_IDLE_S), domains=parsed.get("domains"),
                    tab_id=str(parsed.get("tabId") or PRIMARY_TAB_ID), min_model=parsed.get("minModel"), max_model=parsed.get("maxModel"))
            elif op == "akinakes_update":
                fields = {k: parsed[k] for k in ("name", "purpose", "description", "conditions", "mode", "minModel", "maxModel", "idleS", "domains", "tabId") if k in parsed}
                data = akinakes_agents.update(agent_id, **fields)
            elif op == "akinakes_suspend":
                data = akinakes_agents.suspend(agent_id)
            elif op == "akinakes_resume":
                data = akinakes_agents.resume(agent_id)
            elif op == "akinakes_delete":
                data = akinakes_agents.delete(agent_id)
            elif op == "akinakes_stop_all":
                data = akinakes_agents.stop_everything()
            elif op == "akinakes_resume_all":
                akinakes_agents.resume_everything()
                data = True
            elif op == "akinakes_tabs":
                data = sorted(t for t in sessions if not t.startswith("_"))
            else:
                raise ValueError(f"unknown op {op}")
        except (ValueError, TypeError) as exc:
            return {"type": "control_response", "op": op, "ok": False, "stderr": str(exc), "requestId": request_id}
        if op not in ("akinakes_list", "akinakes_detail", "akinakes_tabs"):
            log_event("engine", "akinakes_control", op=op, id=agent_id)
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(data, ensure_ascii=False), "requestId": request_id}
    if op == "local_stt_get":
        stdout = json.dumps({"enabled": is_local_stt_enabled(WORKSPACE_DIR), "available": is_local_stt_available()})
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "local_stt_set":
        if not isinstance(parsed.get("enabled"), bool):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "local_stt_set requires a boolean 'enabled'", "requestId": request_id}
        log_event("engine", "local_stt_set", enabled=parsed["enabled"])
        set_local_stt_enabled(WORKSPACE_DIR, parsed["enabled"])
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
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
    if op == "ratatosk_status_get":
        owner_email = logged_in_email() if is_logged_in() else None
        caroline_email = own_ratatosk_email(WORKSPACE_DIR) if has_own_ratatosk_account(WORKSPACE_DIR) else None
        log_event("engine", "ratatosk_status_get", owner_email=owner_email, caroline_email=caroline_email)
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"ownerEmail": owner_email, "carolineEmail": caroline_email}), "requestId": request_id}
    if op == "ratatosk_channel_status":
        # Diagnostic-only: the headless owner-DM poll loop's own internal
        # state (tick count, cached groupId, cursor, last error) -- lets a
        # human (or a script over /api/control) see what it's actually
        # doing without needing to grep caroline.log by hand.
        status = get_delta_channel_status()
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op == "slack_channel_status":
        # Same diagnostic-only shape as ratatosk_channel_status above.
        status = get_slack_channel_status()
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op == "telegram_channel_status":
        status = get_telegram_channel_status()
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op == "discord_channel_status":
        status = get_discord_channel_status()
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op == "whatsapp_channel_status":
        status = get_whatsapp_channel_status()
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op == "messenger_channel_status":
        status = get_messenger_channel_status()
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op in ("facebook_channel_status", "linkedin_channel_status"):
        status = web_service_channel.get_status(op.split("_")[0])
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op == "signal_channel_status":
        status = get_signal_channel_status()
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps(status), "requestId": request_id}
    if op == "ratatosk_own_account_register":
        log_event("engine", "ratatosk_own_account_register")
        result = await ensure_own_ratatosk_account(WORKSPACE_DIR)
        log_event("engine", "ratatosk_own_account_register_result", ok=result.get("ok"), email=result.get("email"), error=result.get("error"))
        return {
            "type": "control_response", "op": op, "ok": bool(result.get("ok")),
            "stdout": json.dumps({"email": result.get("email")}) if result.get("ok") else None,
            "stderr": None if result.get("ok") else result.get("error"),
            "requestId": request_id,
        }
    if op == "ratatosk_stop_session":
        # Settings-UI half of the "can't stop a Ratatosk-launched session"
        # fix (2026-09-23) -- the other half is the "/stop" chat-command in
        # ratatosk_channel.py, reachable without any desktop app/WS
        # connection at all. Both share _ratatosk_stop_session().
        stopped = _ratatosk_stop_session()
        log_event("engine", "ratatosk_stop_session_control", stopped=stopped)
        return {"type": "control_response", "op": op, "ok": True, "stdout": json.dumps({"stopped": stopped}), "requestId": request_id}
    if op == "visual_model_download_done":
        # Reported by the native WPF host (via chat.js's relay -- see
        # chat.js's own window.chrome.webview message listener) once a
        # visual_model_download_start it was sent (main.py's flush loop
        # above, or visual_models_plugin.py's immediate trigger) actually
        # finishes, one way or the other. On success, removes the pending
        # marker and tells the user proactively -- purchase_visual_model's
        # own result text explicitly warns the model isn't usable yet, so
        # this is the other half of that promise: an actual "it's ready"
        # follow-up, not silence. On failure, LEAVES the pending marker (a
        # future flush -- next app launch -- retries it automatically,
        # same flat-retry-forever shape every other self-healing mechanism
        # in this codebase already uses) but still tells the user now
        # rather than only ever finding out by asking.
        model_name = parsed.get("modelName")
        ok = bool(parsed.get("ok"))
        error = parsed.get("error")
        log_event("engine", "visual_model_download_done", model_name=model_name, ok=ok, error=error)
        if ok and model_name and drop_legacy_model_safely(model_name) and send is not None and is_visual_mode_enabled(WORKSPACE_DIR):
            # The old .xcfa was the file in use: point the host at the .fxa that replaced it.
            await send({"type": "visual_mode_config", "enabled": True, "modelPath": (resolve_visual_model(WORKSPACE_DIR) or {}).get("modelPath")})
        if ok and model_name in BUILTIN_MODEL_NAMES and send is not None and not missing_builtin_models(WORKSPACE_DIR):
            # The models of her animation are all here: she introduces herself, once.
            from app import intro

            intro.note_models_arrived(WORKSPACE_DIR)
            if (intro_event := intro.message(WORKSPACE_DIR)) is not None:
                await send(intro_event)
        if model_name in BUILTIN_MODEL_NAMES:
            # The Settings-toggle-triggered download (visual_mode_set above),
            # not a purchased model -- tracked in its own pending list, and
            # "enabled" only gets persisted true once every file the current
            # persona needs (both its A and B day-parity files) is actually
            # on disk, not just this one.
            remove_pending_builtin_download(WORKSPACE_DIR, model_name)
            if ok:
                _spawn_model_downloads(ensure_filler_packs())
            # The models are also fetched in the background at every start, whether or not Visual Mode is on (see
            # visual_mode.BackgroundDownloads): the feature is switched on here ONLY when the Settings toggle asked for it
            # (enableWhenReady), never because a file happened to arrive.
            next_background = background_downloads.done(model_name, ok)
            if is_enable_when_ready(WORKSPACE_DIR):
                if ok and not missing_builtin_models(WORKSPACE_DIR):
                    set_visual_mode_enabled(WORKSPACE_DIR, True)
                    vm_model = resolve_visual_model(WORKSPACE_DIR)
                    if send is not None:
                        await send({"type": "visual_mode_config", "enabled": True, "modelPath": (vm_model or {}).get("modelPath")})
                elif not ok and send is not None:
                    # Leave enabled=false (it was never set true for this
                    # attempt) -- just tell the page so an optimistically-checked
                    # checkbox reverts instead of lying about the real state.
                    await send({"type": "visual_mode_config", "enabled": False, "modelPath": None})
            if next_background and send is not None:
                _spawn_model_downloads(_start_background_model(send, next_background))
            return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
        if model_name:
            primary = primary_session()
            if ok:
                remove_pending_visual_model_download(model_name)
                if primary is not None:
                    primary.inject_proactive(
                        f'[Visual Mode model "{model_name}" finished downloading and is ready -- you can now offer '
                        f"to activate it with activate_visual_model if the user wants to use it.]"
                    )
            elif primary is not None:
                primary.inject_proactive(
                    f'[Visual Mode model "{model_name}" failed to download: {error or "unknown error"}. It will '
                    "retry automatically next time the app starts -- let the user know if they ask.]"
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
            settings_mirror.schedule_sync(WORKSPACE_DIR)  # a fresh install gets its settings back from Notes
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
            current_mode = "sw" if ON_PHONE else "claude"
            save_chat_mode(WORKSPACE_DIR, tab_id, current_mode)
        available = await _tab_available(tab_id)
        _available_cache[tab_id] = (time.monotonic(), available)
        stdout = json.dumps({"mode": current_mode, "eligible": available["sw"], "available": available})
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "chat_mode_set":
        tab_id = str(parsed.get("tabId") or (session.tab_id if session is not None else PRIMARY_TAB_ID))
        requested_mode = parsed.get("mode")
        if requested_mode not in ("claude", "sw", "openai"):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "mode must be 'claude', 'sw' or 'openai'", "requestId": request_id}
        if requested_mode == "claude" and ON_PHONE:
            return {"type": "control_response", "op": op, "ok": False, "stderr": "Claude is not available on a phone.", "requestId": request_id}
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
        from app import task_executors

        task_executors.tab_closed(tab_id)      # the tasks under way go on as the first tab's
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
    if op in ("notification_policy_get", "notification_policy_set"):
        if op == "notification_policy_set":
            if parsed.get("digestMinutes"):
                notification_policy.set_digest_minutes(WORKSPACE_DIR, int(parsed["digestMinutes"]))
            if parsed.get("questionReminderMinutes"):
                notification_policy.set_question_reminder_minutes(WORKSPACE_DIR, int(parsed["questionReminderMinutes"]))
            if parsed.get("service") and parsed.get("mode") in notification_policy.MODES:
                notification_policy.set_entry(WORKSPACE_DIR, parsed["mode"], service=parsed["service"], account="owner")
        return {"type": "control_response", "op": op, "ok": True, "requestId": request_id,
                "stdout": json.dumps({**notification_policy.load(WORKSPACE_DIR), "services": notification_policy.SERVICES}, ensure_ascii=False)}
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
        if send is not None:
            _spawn_model_downloads(_start_background_model(send, background_downloads.retarget(WORKSPACE_DIR)))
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
    if op == "visual_mode_get":
        model = resolve_visual_model(WORKSPACE_DIR)
        stdout = json.dumps({
            "enabled": is_visual_mode_enabled(WORKSPACE_DIR),
            # Per explicit instruction (2026-10-05): "available" now means
            # the PERSONA supports Visual Mode at all (caroline/peter), not
            # that the multi-GB model is already downloaded -- a missing
            # file no longer disables the checkbox, it's exactly what
            # visual_mode_set below downloads on demand when turned on.
            "available": profile_supports_visual_mode(WORKSPACE_DIR),
            "source": model["source"] if model else None,
        })
        return {"type": "control_response", "op": op, "ok": True, "stdout": stdout, "requestId": request_id}
    if op == "visual_mode_set":
        if not isinstance(parsed.get("enabled"), bool):
            return {"type": "control_response", "op": op, "ok": False, "stderr": "visual_mode_set requires a boolean 'enabled'", "requestId": request_id}
        requested = parsed["enabled"]
        log_event("engine", "visual_mode_set", enabled=requested)
        if not requested:
            set_visual_mode_enabled(WORKSPACE_DIR, False)
            return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
        missing = missing_builtin_models(WORKSPACE_DIR)
        if not missing:
            set_visual_mode_enabled(WORKSPACE_DIR, True)
            return {"type": "control_response", "op": op, "ok": True, "requestId": request_id}
        # Per explicit instruction (2026-10-05): models are no longer
        # bundled at install time -- turning this on for a persona that
        # isn't downloaded yet starts fetching its two day-parity files
        # (CarolineA/B or PeterA/B) now, over the SAME WS mechanism already
        # built for a purchased model (visual_models_plugin.py), just
        # pointed at BUILTIN_MODELS_BASE_URL. `enabled` isn't persisted
        # true yet -- visual_model_download_done flips it once every
        # needed file actually lands (see that handler below), so a user
        # who closes the app mid-download doesn't end up with the toggle
        # silently "on" over nothing.
        # (2026-10-27) The same files are also fetched in the background at every start whether or not this toggle is on
        # (visual_mode.BackgroundDownloads), so what the toggle asks for now may already be on its way: the toggle only
        # takes over the files of this persona (it wants them first) and records that Visual Mode is to be switched on
        # when they are all there (enableWhenReady).
        log_event("engine", "visual_mode_builtin_download_needed", missing=missing)
        problem = await builtin_space_problem(missing)
        if problem:
            if send is not None:
                await send({"type": "visual_mode_config", "enabled": False, "modelPath": None})
                await send(download_refused_message(problem))
            return {"type": "control_response", "op": op, "ok": False, "stderr": problem, "requestId": request_id}
        set_enable_when_ready(WORKSPACE_DIR, True)
        for name in missing:
            background_downloads.taken_over(name)
            add_pending_builtin_download(WORKSPACE_DIR, name)
            await trigger_builtin_download_now(name)
        return {
            "type": "control_response", "op": op, "ok": True,
            "stdout": json.dumps({"downloading": missing}), "requestId": request_id,
        }
    if op == "shutdown_sync":
        # Best-effort: the WPF shell calls this before killing the backend
        # process, which doesn't wait for a real answer -- this just gets
        # the memory-backup nudge queued as fast as possible.
        #
        # Bug fix (2026-10-19), confirmed live from caroline.log: this used
        # to go straight to primary_session().inject_proactive(...) -- the
        # PRIMARY tab's own real, visible session. Since shutdown_sync never
        # waits for the turn to finish (the process gets killed right after),
        # this turn's own pending-turn file (durability.py, keyed on the
        # PRIMARY tab id) was left populated on almost every single close --
        # confirmed by 7 separate "resuming_unfinished_turn" log entries over
        # the last 2 days, all tab_id "1", all this exact BACKUP_NUDGE text.
        # Two confirmed consequences: (a) main.py's own "fresh launch ->
        # greet" check a few hundred lines up reads peek_pending_turn for the
        # PRIMARY tab and skips the greeting whenever it's truthy -- so the
        # startup greeting silently stopped firing on almost every launch;
        # (b) the resumed backup turn then ran as a REAL, visible-tab reply,
        # bypassing deliver_relayed_reply's own check_background_relay_worth
        # gate entirely (that gate only ever runs for a pseudo-tab's own
        # result being RELAYED into a real tab -- see pseudo_tab.py's own
        # _flush_pending_pseudo_turn), so a model reply that didn't say
        # exactly [[NO_UPDATE]] reached the user's real chat unfiltered.
        #
        # Fixed by routing through the SAME pseudo-tab indirection
        # _on_reminder_due already uses for the hourly version of this exact
        # chore (see that function, a few hundred lines up) -- the pseudo
        # session has its own, separate pending-turn file, so it never
        # blocks the primary tab's own fresh-launch greeting, and its result
        # (if the model ever does say something) is relayed through
        # deliver_relayed_reply/check_background_relay_worth like every
        # other background chore's output already is.
        log_event("engine", "shutdown_sync")
        # 2026-10-26: the backup is done by code (app/vault_backup.py), no model turn; a short wait at most --
        # the shell kills the process right after asking.
        try:
            await asyncio.wait_for(vault_backup.backup_now(WORKSPACE_DIR), 8.0)
        except Exception as exc:  # noqa: BLE001 -- best effort
            log_event("engine", "shutdown_sync_backup_failed", error=str(exc)[:200], error_type=type(exc).__name__)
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


async def _handle_control_request_and_reply(websocket: WebSocket, data: dict[str, Any], session: ChatSession | None) -> None:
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
    if remote_tabs.parse(tab_id) is not None:
        # A tab of another machine of the account (owner, 2026-12-27): no session here, she works there; this window is
        # its companion (app/remote_tabs.py). What the page asks that is not the tab's (settings) is this machine's.
        window = remote_tabs.RemoteWindow(
            WORKSPACE_DIR, tab_id, websocket.send_json,
            lambda data: handle_control_request(data, websocket.send_json, None), COMPANION_INBOX_INTERVAL_S,
        )
        try:
            await window.serve(websocket.receive_json)
        except WebSocketDisconnect:
            log_event("ws", "disconnected", tab_id=tab_id)
        return
    if tab_id == SETTINGS_TAB_ID:
        # Her settings in a browser tab of their own (the owner, 2026-12-30: «отдельную вкладку с настройками Кэролайн, а не
        # поверх ее панели»): the window is no chat tab, so no session is made for it; it only reads and changes the settings,
        # answered as any tab's settings are.
        try:
            while True:
                data = await websocket.receive_json()
                if data.get("type") == "control_request":
                    asyncio.create_task(_handle_control_request_and_reply(websocket, data, None))
        except WebSocketDisconnect:
            log_event("ws", "disconnected", tab_id=tab_id)
        return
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
    if tab_id.isdigit():
        await websocket.send_json(_tabs_directory_event())   # the tab strip around the window: tabs here and on other machines

    # Bug fix (2026-09-10): confirmed live -- this was never ported from
    # server.ts at all (flagged as a known gap in the migration plan and
    # never circled back to). Without it, VisualModeManager.Configure()
    # (Windows/Caroline/VisualModeManager.cs) never runs, the render model
    # never warms up, and EVERY Visual Mode attempt permanently falls back
    # to plain audio (confirmed live: "HandleAudioAsync -- model not
    # warmed (yet), signaling fallback." on 3/3 real TTS calls, even
    # though visual_mode_is_enabled/resolve_model both correctly reported
    # true). Sent once per backend-process lifetime, primary tab only --
    # same scope as the startup greeting below, matches server.ts exactly
    # (hasSentVisualModeConfig).
    global _has_sent_visual_mode_config
    if tab_id == PRIMARY_TAB_ID and not _has_sent_visual_mode_config:
        _has_sent_visual_mode_config = True
        vm_enabled = is_visual_mode_enabled(WORKSPACE_DIR)
        vm_model = resolve_visual_model(WORKSPACE_DIR)
        log_event("engine", "visual_mode_config_sent", enabled=vm_enabled, model_path=(vm_model or {}).get("modelPath"))
        await websocket.send_json({"type": "visual_mode_config", "enabled": vm_enabled, "modelPath": (vm_model or {}).get("modelPath")})

        # Downloads wait for a real window; asking the server for sizes must not hold up the connection.
        _spawn_model_downloads(_start_model_downloads(websocket.send_json))
        # The day after the models arrived (or the first start after that day) she tells about Ferret, once.
        from app import intro

        if (ferret_event := intro.ferret_message(WORKSPACE_DIR)) is not None:
            await websocket.send_json(ferret_event)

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
                # suppressed it, and a resumed real task ran 8 minutes in silence); so does her own note that went
                # on with the owner's work; the resumed matter of an outside event stays without one.
                suppress_narration=not unfinished_turn.owner_work,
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
                observe_user_message(WORKSPACE_DIR, tab_id, data.get("text", ""), bool(data.get("voice")), data.get("voiceTranscript"))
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
