"""Uniform start/status/(partial)/stop contract for EVERY plugin tool call --
explicit architectural requirement (2026-09-09): no operation ever blocks
the caller until completion. Generalizes patterns already proven piecemeal
in the current system (caroline-email's send/delete/etc already return
immediately and report outcome via a proactive nudge; viewer.ts's
open_in_viewer does the same; reforce/Camerlengo's ProcessorDispatch.py
implements the identical job:registerProcessor/pollForWork/submitResult
shape for heavy GPU work) into one uniform mechanism every plugin tool gets
automatically, not something each plugin author reimplements.

Confirmed design (2026-09-09): ONE contract for every tool, not two tiers --
a tool expected to finish fast doesn't skip the protocol, it just satisfies
it near-instantly. See dispatch()'s FAST_PATH_TIMEOUT_S: every call is
raced against a short window; if the handler finishes within it, the
"start" response already carries status="done" and the real result (no
polling needed for the common case); if not, "start" returns immediately
with status="running" and an operation_id, and the SAME two generic tools
below (check_operation_status/stop_operation -- registered once at the
engine level, not per-plugin) let the caller poll for status/partial data
or cancel it.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from claude_agent_sdk import McpServerConfig, SdkMcpTool, create_sdk_mcp_server, tool as sdk_tool

from app import memory_nudge, tab_profile
from app.durability import clear_pending_operation, save_pending_operation
from app.logging_setup import log_event
from app.file_facts import file_transfers_in
from app.session_context import (check_file_transfer, check_send_action, get_action_closer, get_inject_proactive, get_permission_block,
                                 get_reply_watch, get_tab_id, has_permission_block, note_send_identity, send_was_own)
from app.workspace_dir import WORKSPACE_DIR

# How long dispatch() waits before giving up on returning a "done" result
# synchronously and instead returning a bare operation_id for polling.
# Short enough that a fast tool (get_current_time, a quick HTTP call) never
# pays any polling ceremony; long enough not to be a meaningless race for
# anything that's actually fast. Confirmed live (2026-09-09): a native-exe
# subprocess call (mouse.exe --action Position) measured 78-95ms end to end
# on its own, but 200ms wasn't a reliable margin above that once Python-side
# dispatch/logging overhead and asyncio's own per-process subprocess-spawn
# setup cost are added in -- widened to keep native-exe tools (the majority
# of Phase 2's ported plugins) landing on the fast path consistently rather
# than flapping between "done" and "running" run to run.
# Per explicit instruction (2026-10-15), after a real incident (Caroline sent
# a Telegram message AS the user, account="owner", with no approval for that
# specific identity choice -- see session_context.py's own
# register_send_action_guard docstring for the full mechanism this triggers):
# a structural fact, not a judgment call -- reliable to hardcode, unlike
# PermissionGuard's own "is this communication on the user's behalf" question,
# which stays the model's call. Broad on purpose (a false positive here just
# costs one extra cheap summarize+guard round-trip on something harmless;
# under-triggering is the dangerous direction).
_SEND_TOOL_NAME_MARKER = "send"
# The money actions the guard also covers, beside the send-type calls above.
_FINANCIAL_TOOLS = frozenset({"purchase_visual_model"})
# Publishing tools whose names do not say "send" (2026-12-02: a post or a comment in the owner's name went out with no
# check at all, while every message needed his yes to the final text). They are checked as sends.
_PUBLISHING_TOOLS = frozenset({"facebook_post", "facebook_comment"})


def _is_send(tool_name: str) -> bool:
    return _SEND_TOOL_NAME_MARKER in tool_name.lower() or tool_name in _PUBLISHING_TOOLS


def _standing_agent_of(tab_id: str | None) -> str | None:
    """The Akinakes agent whose round this call is made in (app/akinakes_agents.py), or None."""
    from app import akinakes_agents, pseudo_tab  # local: both import this module's neighbours
    if not tab_id or not pseudo_tab.is_pseudo_tab_id(tab_id):
        return None
    activity = pseudo_tab.activity_id_from_pseudo(tab_id)
    return activity if akinakes_agents.is_agent_activity(activity) else None


def _done_once_in_task(tab_id: str | None, tool_name: str) -> str:
    """The task (app/task_cards.py) whose card keeps this send, publication or payment, so that whoever takes the task up after a
    failure does not make it again; "" for any other call."""
    if not _guarded_action(tool_name):
        return ""
    from app import task_model

    card = task_model.card_of_tab(tab_id)
    return card["id"] if card is not None else ""


def _guarded_action(tool_name: str) -> bool:
    """A call the permission guard exists for: a send on the user's behalf, or
    spending money. Every other call -- reading, searching, drafting -- is not an
    action and is never stopped by a pending block (2026-10-22, per explicit
    instruction: "Должно останавливаться только ДЕЙСТВИЕ, но не рассуждение";
    seen on the test box: a pending block stopped the whole turn at its first
    request_info, before anything was drafted, and the user got nothing)."""
    return _is_send(tool_name) or tool_name in _FINANCIAL_TOOLS

# Per explicit instruction (2026-10-30): a call waits this long for its own result before answering "running".
# It was 0.5 s, so every tool that took a little longer cost a second model call (check_operation_status) that
# re-read the whole context: 142 of 482 tool calls in one tab over two days, 94 of them answering "done" at
# once. The wait is under CHECK_OPERATION_WAIT_S and the sw engine's STALL_TIMEOUT_S (120 s of no progress).
FAST_PATH_TIMEOUT_S = 30.0
# A completion notice for an operation the caller walked away from waits
# this long first; if the model has meanwhile collected the result itself
# with check_operation_status, the notice is not sent (see
# _notify_unless_collected).
NOTIFY_GRACE_S = 10.0
# Per explicit instruction (2026-10-29): check_operation_status waits up to this long for
# a running operation to finish before answering "running". It used to answer at once, and
# every answer is a whole model call with the whole context: the 2-hourly mail report polled
# 169 times in one day, each poll ~740k tokens of context. Under the sw engine's
# STALL_TIMEOUT_S (120 s of no progress) so a wait never reads as a stalled turn.
CHECK_OPERATION_WAIT_S = 60.0

# A tool result's pictures reach the model as pictures, never as their encoded text (2026-12-11, root-caused
# on a builder's logs: a background viewer_screenshot finished, its completion notice wrote the result with
# str(), and the 1.1M-character base64 PNG went into one internal turn; the session compacted 88 times in
# 90 minutes trying to fit it). Every path a result takes into a turn goes through split_media().
_IMAGE_MIME_RE = r"image/(?:png|jpeg|jpg|gif|webp)"
_DATA_URL_RE = re.compile(r"data:(" + _IMAGE_MIME_RE + r");base64,([A-Za-z0-9+/=]+)")
_ANY_DATA_URL_RE = re.compile(r"data:[\w.+/-]+;base64,[A-Za-z0-9+/=]{200,}")
_LONG_BASE64_RE = re.compile(r"[A-Za-z0-9+/]{2000,}={0,2}")
# The most text one internal turn carries; a longer note is cut, and its whole text saved to a file it names.
INTERNAL_TEXT_MAX_CHARS = 60_000


def _image_block(data: str, mime: str) -> dict[str, Any]:
    return {"type": "image", "data": data, "mimeType": "image/jpeg" if mime == "image/jpg" else mime}


def _strip_text(text: str, images: list[dict[str, Any]]) -> str:
    def take(m: re.Match[str]) -> str:
        images.append(_image_block(m.group(2), m.group(1)))
        return f"[image {len(images)} attached]"
    text = _DATA_URL_RE.sub(take, text)
    text = _ANY_DATA_URL_RE.sub(lambda m: f"[{len(m.group(0))} characters of encoded data left out]", text)
    return _LONG_BASE64_RE.sub(lambda m: f"[{len(m.group(0))} characters of encoded data left out]", text)


def split_media(value: Any, images: list[dict[str, Any]] | None = None) -> tuple[Any, list[dict[str, Any]]]:
    """(value without its pictures and encoded blobs, the pictures as MCP image blocks). Finds an
    image_base64 field (with mime_type), MCP image blocks in a content list, data: URLs in any string,
    and replaces any other long base64 run with a note of its length."""
    images = [] if images is None else images
    if isinstance(value, str):
        return _strip_text(value, images), images
    if isinstance(value, dict):
        if value.get("type") == "image" and isinstance(value.get("data"), str):
            images.append(_image_block(value["data"], str(value.get("mimeType") or "image/png")))
            return {"type": "text", "text": f"[image {len(images)} attached]"}, images
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key == "image_base64" and isinstance(item, str):
                images.append(_image_block(item, str(value.get("mime_type") or "image/png")))
                out[key] = f"[image {len(images)} attached]"
            else:
                out[key] = split_media(item, images)[0]
        return out, images
    if isinstance(value, (list, tuple)):
        return [split_media(item, images)[0] for item in value], images
    return value, images


def images_as_attachments(images: list[dict[str, Any]], stem: str) -> list[dict[str, Any]]:
    """MCP image blocks as the attachments a turn takes (name, mimeType, dataBase64)."""
    out = []
    for i, block in enumerate(images, 1):
        ext = block["mimeType"].split("/", 1)[1]
        out.append({"name": f"{stem}-{i}.{ext}", "mimeType": block["mimeType"], "dataBase64": block["data"]})
    return out


def cap_internal_text(text: str, workspace_dir: str | None = None) -> str:
    """An internal turn's text without encoded blobs and at most INTERNAL_TEXT_MAX_CHARS long: a longer one
    keeps its head, and its whole text is saved under uploads/ with the path named, so nothing is lost and
    no note can outgrow a compacted context."""
    stripped = _strip_text(text, [])
    if len(stripped) <= INTERNAL_TEXT_MAX_CHARS:
        return stripped
    note = ""
    try:
        directory = Path(workspace_dir or WORKSPACE_DIR) / "uploads"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"internal-note-{uuid.uuid4().hex[:12]}.txt"
        path.write_text(text, encoding="utf-8")
        note = f" The whole text is saved at {path}; read the parts you need from there."
    except OSError as exc:
        log_event("engine", "internal_note_save_failed", error=str(exc)[:200])
    log_event("engine", "internal_note_cut", text_len=len(text), kept=INTERNAL_TEXT_MAX_CHARS)
    return (stripped[:INTERNAL_TEXT_MAX_CHARS]
            + f"\n[... {len(stripped) - INTERNAL_TEXT_MAX_CHARS} more characters cut: an internal note is at most "
            f"{INTERNAL_TEXT_MAX_CHARS} characters.{note}]")

# Per explicit instruction (2026-10-12): every tool whose successful
# completion means "Caroline just sent a message on a channel" -- the hook
# point for the reply-expected auto-checker (see session_context.py's
# register_reply_watch and chat_session.py's _on_outbound_message_sent).
# Named here, the one place both engines' tool calls already funnel
# through, rather than threading a call into each plugin's own send
# handler individually.
REPLY_WATCH_CHANNEL_BY_TOOL = {
    "email_send": "email",
    "email_send_reply": "email",
    "discord_send_message": "discord",
    "delta_send_message": "delta",
    "signal_send_message": "signal",
    "slack_send_message": "slack",
    "telegram_send_message": "telegram",
    "whatsapp_send_message": "whatsapp",
}

ReportProgress = Callable[[Any], None]
ToolHandler = Callable[[dict[str, Any], ReportProgress], Awaitable[dict[str, Any]]]


@dataclass
class Operation:
    id: str
    tool_name: str
    status: str = "running"  # "running" | "done" | "error" | "cancelled"
    partial: Any | None = None
    result: Any | None = None
    error: str | None = None
    started_at: float = field(default_factory=time.monotonic)
    # What the call was given, shortened: the progress narrator says from it WHAT is being waited for (2026-11-27).
    args_preview: str = ""
    # The tool and its whole arguments: a result equal to the one the same call gave before is not sent again (app/tool_output.py).
    call_key: str = ""
    task: "asyncio.Task[Any] | None" = None
    # Per explicit instruction (2026-09-10): which tab's turn started this
    # operation (session_context.py's get_tab_id(), sampled once at
    # creation time) -- lets ChatSession.stop() cancel exactly ITS OWN
    # tab's in-flight background operations without touching another
    # tab's still-running work, since this registry is process-wide, not
    # per-tab. None if dispatch() was somehow called outside a live
    # ChatSession turn (a throwaway test script) -- such an operation is
    # simply never matched by any tab's stop().
    tab_id: str | None = None
    # Per explicit instruction (2026-09-15): set True by dispatch() exactly
    # when an operation leaves the FAST_PATH_TIMEOUT_S window (the "running"
    # outcome, not "done") -- i.e. the caller already walked away without
    # the real result in hand. Confirmed live as a real, "regular" gap: a
    # background operation (an 8-mailbox cleanup the model explicitly
    # promised to report back on) had no way to surface its own completion
    # unless something happened to poll check_operation_status again later
    # -- nothing guaranteed that. run()'s own completion checks this flag
    # to fire a proactive nudge automatically; a fast-path operation never
    # needs one, since its result already reached the caller synchronously.
    notify_on_completion: bool = False
    # Set when check_operation_status handed out the final result: the
    # completion notice would only repeat it (bug fix 2026-10-10, confirmed
    # live: 199 polls in one session, and most results then came a second
    # time, whole, in an "[Internal: a background operation ...]" turn).
    collected: bool = False


class OperationRegistry:
    """One per backend process (not per tab/session) -- operation ids are
    globally unique and short-lived (cleared once observed as done/error/
    cancelled via a status check, so this never grows unbounded)."""

    def __init__(self) -> None:
        self._ops: dict[str, Operation] = {}

    def create(self, tool_name: str, tab_id: str | None = None) -> Operation:
        op = Operation(id=uuid.uuid4().hex[:12], tool_name=tool_name, tab_id=tab_id)
        self._ops[op.id] = op
        return op

    def get(self, operation_id: str) -> Operation | None:
        return self._ops.get(operation_id)

    def forget(self, operation_id: str) -> None:
        self._ops.pop(operation_id, None)

    def running_for_tab(self, tab_id: str) -> list[Operation]:
        """Operations genuinely still running for this tab right now --
        the same ground truth cancel_for_tab (below) already uses, and
        (2026-10-11) what the progress narrator's own fact-gathering was
        missing: _pending_tool_calls (raw SDK ToolUseBlock tracking) only
        covers the brief window before dispatch() answers with
        {operation_id, status} and the real work moves here, so a tool
        that's genuinely still running looked like "nothing running" to
        the narrator for the tool's entire actual duration."""
        return [op for op in self._ops.values() if op.tab_id == tab_id and op.status == "running"]

    def cancel_for_tab(self, tab_id: str, keep_tools: frozenset[str] = frozenset()) -> int:
        """Cancels every still-running operation tagged with this tab_id --
        called from ChatSession.stop() alongside client.interrupt() so
        Stop actually reaches a tool call that already crossed dispatch()'s
        fast-path window and became a detached background task (interrupt()
        alone only stops the model's own generation stream, not that
        task). Returns how many were actually cancelled, for logging.

        `keep_tools`: tool names whose operations are left to finish. A
        write into memory is one: half of it may already be on the server,
        so it is allowed to complete whatever else Stop tears down."""
        cancelled = 0
        for op in self._ops.values():
            if op.tool_name in keep_tools:
                continue
            if op.tab_id == tab_id and op.status == "running" and op.task is not None and not op.task.done():
                op.task.cancel()
                cancelled += 1
        return cancelled


REGISTRY = OperationRegistry()

# tool name -> what a person waits for while it runs, in plain words; a plugin adds its slow tools (the progress narrator reads it)
WAITS_FOR: dict[str, str] = {}


def _notify_unless_collected(plugin_name: str, op: Operation) -> None:
    if op.collected:
        log_event(f"plugin:{plugin_name}", "operation_completion_notice_skipped", tool=op.tool_name, operation_id=op.id)
        return
    _notify_operation_completed(plugin_name, op)


def _notify_operation_completed(plugin_name: str, op: Operation) -> None:
    """Per explicit instruction (2026-09-15): confirmed live as a real,
    "regular" gap -- a background operation the model already walked away
    from (dispatch()'s slow-path "running" outcome) had no way to surface
    its own completion; nothing guaranteed anyone would ever poll
    check_operation_status again to find out. Fires a proactive nudge into
    the SAME tab's session via session_context.get_inject_proactive
    (mirrors viewer_plugin.py's editor_result -> inject_proactive pattern
    for the identical "async thing finished, tell the model" shape). Silent
    no-op outside a live ChatSession turn (get_inject_proactive returns
    None then) -- a throwaway test script's dispatched operation has no
    session to notify, same non-fatal shape as get_tab_id()."""
    inject = get_inject_proactive()
    if inject is None:
        return
    images: list[dict[str, Any]] = []
    if op.status == "done":
        result, images = split_media(op.result)
        outcome = f"finished successfully. Result: {result}" + (
            f" ({len(images)} image(s) of the result are attached to this note.)" if images else "")
    elif op.status == "error":
        outcome = f"failed with an error: {op.error}"
    else:
        return
    known = ""
    try:
        from app.background_context import context_block
        from app.pseudo_tab import is_pseudo_tab_id, real_tab_id_from_pseudo
        from app.session_context import get_sessions_getter

        owner = real_tab_id_from_pseudo(op.tab_id) if op.tab_id and is_pseudo_tab_id(op.tab_id) else op.tab_id
        known = context_block(WORKSPACE_DIR, owner, get_sessions_getter()) if owner else ""
    except Exception:  # noqa: BLE001
        pass
    text = (
        f"[Internal: a background operation you started earlier (tool: {op.tool_name}, "
        f"operation_id: {op.id}) just {outcome} You never checked back on this one directly -- "
        "react to it now ONLY if the user has not been told what it shows yet (see the record below, if there is one) and "
        "it matters to them; if they have been told, or it changes nothing for them, reply exactly [[NO_UPDATE]]."
        + (f"\n\n{known}" if known else "") + "]"
    )
    if images:
        inject(text, images_as_attachments(images, f"{op.tool_name}-{op.id[:8]}"))
    else:
        inject(text)
    log_event(f"plugin:{plugin_name}", "operation_completion_notified", tool=op.tool_name, operation_id=op.id, status=op.status, error=op.error)


async def dispatch(
    plugin_name: str, tool_name: str, handler: ToolHandler, args: dict[str, Any], wait_to_end: bool = False,
    plugin_tool: Any = None,
) -> dict[str, Any]:
    """Runs one tool call through the uniform start/status/stop contract.
    Always logs call/result/error/duration at the engine level (see
    plugins/loader.py's wrap_tool, which calls this) -- individual plugins
    never implement their own polling/cancellation plumbing.

    `wait_to_end`: the caller waits for the call's real outcome instead of
    getting "running" after FAST_PATH_TIMEOUT_S. For the small-model
    engine, whose tool loop runs in a worker thread and has no polling of
    its own: a "running" answer there only gave the model an internal
    operation id to talk about -- it told the user about "operation ...
    still running" -- and a later "[Internal: a background operation ...]"
    turn to narrate. The operation stays registered while it runs, so Stop
    (REGISTRY.cancel_for_tab) still cancels it; the envelope's status is
    then "cancelled".

    Per explicit instruction (2026-10-11): before anything else, ask the
    calling ChatSession (via session_context's per-tab registration)
    whether this tab currently has an un-approved action outstanding --
    the SAME check, in front of EVERY plugin tool call in BOTH engines
    (this function is the one place both wrap_tool() and
    _make_executor_fn() funnel through), so there is exactly one place to
    enforce it rather than duplicating a gate per call site. A positive
    answer here also means the ChatSession itself just stopped the whole
    turn (see get_permission_block's own caller-side docstring) -- the
    real handler is never invoked for a blocked call, belt-and-suspenders
    on top of that stop.

    `plugin_tool` (2026-12-23): the tool itself, for its description. A tool that changes something
    (sw.tool.effect) is run once, never repeated by itself, and an answer that never came is checked --
    see app/action_outcome.py.

    Only a guarded action (see _guarded_action) consults that check: anything
    else runs, and the pending block stays armed for the action itself."""
    tab_id = get_tab_id()
    agent = _standing_agent_of(tab_id)
    if agent and tool_name in _FINANCIAL_TOOLS:
        # A standing agent takes no financial decision, whatever its brief says (PLAN-CAROLINE-QA part C, 2026-11-29).
        log_event(f"plugin:{plugin_name}", "operation_blocked_standing_agent_money", tool=tool_name, agent=agent)
        return {"operation_id": "", "status": "error", "error": (
            f"Blocked: {tool_name} spends the owner's money and a standing agent takes no financial decision. Hand the "
            "question to the owner with agent_ask_owner, note it in your notebook, and go on with what does not depend on it.")}
    # An unanswered question holds back sends under the user's name and spending, not her own correspondence
    # (2026-11-30): so a send is first checked for whose it is. The pending block is read before that check, which
    # may arm a new one for the next attempt.
    is_send = _is_send(tool_name)
    pending_before = _guarded_action(tool_name) and has_permission_block(tab_id)
    send_blocked_reason = None
    # A payment is checked fresh at the call too (2026-12-29): the dialogue guard no longer runs for every turn, only
    # for one assessed as possibly acting for the user, so the call itself must not rely on a block it may have armed.
    if is_send or tool_name in _FINANCIAL_TOOLS:
        note_send_identity(tab_id, False)
        send_blocked_reason = await check_send_action(tab_id, tool_name, args)
    own_send = is_send and not send_blocked_reason and send_was_own(tab_id)
    blocked_reason = get_permission_block(tab_id, tool_name, args) if pending_before and not own_send else None
    if blocked_reason:
        log_event(f"plugin:{plugin_name}", "operation_blocked_unapproved", tool=tool_name, reason=blocked_reason)
        return {"operation_id": "", "status": "error", "error": f"Blocked: {blocked_reason} Ask the user explicitly and wait for a real answer before trying this again."}
    # Per explicit instruction (2026-10-15): a SEPARATE, synchronous pre-flight
    # check for send-type calls specifically -- see _SEND_TOOL_NAME_MARKER's own
    # comment and session_context.py's register_send_action_guard docstring for
    # the real incident this closes. The check above only catches an ALREADY-
    # known pending block; this one asks fresh, right now, about THIS exact call,
    # since a risky identity/recipient choice can be made silently inside a
    # single tool call's own arguments with nothing said about it in the visible
    # dialogue beforehand.
    if send_blocked_reason:
        log_event(f"plugin:{plugin_name}", "operation_blocked_unapproved_send", tool=tool_name, reason=send_blocked_reason)
        if agent:
            return {"operation_id": "", "status": "error", "error": f"Blocked: {send_blocked_reason} Do not try it again."}
        # Her own question already stands on the screen (permission_guard._unanswered_question_reason): asking again
        # is what that reason forbids (2026-12-24).
        if "your own account" in send_blocked_reason or "already on the user's screen" in send_blocked_reason:
            return {"operation_id": "", "status": "error", "error": f"Blocked: {send_blocked_reason}"}
        return {"operation_id": "", "status": "error", "error": f"Blocked: {send_blocked_reason} Ask the user explicitly and wait for a real answer before trying this again."}
    # A local file leaving the machine (2026-10-22; saving received files is not checked, 2026-11-10):
    # the session's turn.file.transfer microagent decides, from what is known about
    # the path (app/file_facts.py) and the conversation.
    if file_transfers_in(tool_name, args):
        file_blocked_reason = await check_file_transfer(tab_id, tool_name, args)
        if file_blocked_reason:
            log_event(f"plugin:{plugin_name}", "operation_blocked_file_transfer", tool=tool_name, reason=file_blocked_reason)
            return {"operation_id": "", "status": "error", "error": f"Blocked: {file_blocked_reason}"}
    if plugin_tool is not None and await asyncio.to_thread(_tool_changes, plugin_tool, tab_id):
        from app import action_outcome

        instead = await action_outcome.before_repeat(tab_id, plugin_name, tool_name, args)
        if instead is not None:
            return instead
        handler = action_outcome.guard(plugin_name, tool_name, handler, tab_id)
    once = _done_once_in_task(tab_id, tool_name)
    if once:
        from app import task_cards

        if refused := task_cards.begin_action(once, tool_name, args):
            log_event(f"plugin:{plugin_name}", "operation_blocked_done_in_task", tool=tool_name, task=once, reason=refused[:200])
            return {"operation_id": "", "status": "error", "error": f"Blocked: {refused}"}
    op = REGISTRY.create(tool_name, tab_id=tab_id)
    op.args_preview = json.dumps(args, ensure_ascii=False, default=str)[:200] if args else ""
    op.call_key = f"{tool_name} {json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)}"
    memory_note = memory_nudge.note_tool_call(op.tab_id, tool_name)

    def report_progress(data: Any) -> None:
        op.partial = data

    async def run() -> Any:
        try:
            result = await handler(args, report_progress)
            op.status = "done"
            op.result = result
            if once:
                from app.action_outcome import pending_for

                if not pending_for(tab_id, tool_name):        # unclear whether it went: the card keeps it so
                    task_cards.end_action(once, tool_name, args, ok=not (isinstance(result, dict) and result.get("is_error")))
            channel = REPLY_WATCH_CHANNEL_BY_TOOL.get(tool_name)
            if channel:
                watch = get_reply_watch(tab_id)
                if watch:
                    watch(channel, args, result)
            # Per explicit instruction (2026-10-18), the action-boundary
            # tracking system's point 2: the operation an earlier
            # register_send_action_guard call (_check_action_before_send)
            # stashed closes the moment its own real handler succeeds --
            # same success path REPLY_WATCH_CHANNEL_BY_TOOL fires from just
            # above. A no-op whenever this call had no action tied to it
            # (get_action_closer's own callee reads and clears its own
            # stashed state, so this is safe to call unconditionally after
            # every successful tool call, not just send-type ones).
            closer = get_action_closer(tab_id)
            if closer:
                closer()
            if channel:
                _record_finished_send(tab_id, tool_name, args)
            return result
        except asyncio.CancelledError:
            op.status = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 -- must surface, not swallow
            if once and (isinstance(exc, (FileNotFoundError, PermissionError)) or not isinstance(exc, (TimeoutError, OSError))):     # a broken line may come after it went
                task_cards.end_action(once, tool_name, args, ok=False)
            op.status = "error"
            op.error = str(exc)
            raise
        finally:
            # Per explicit instruction (2026-09-15): only for an operation
            # dispatch() already told its caller "running" for (see the
            # TimeoutError branch below, which sets notify_on_completion)
            # -- a fast-path operation's caller already has the real
            # result synchronously, nothing to notify. Never for
            # "cancelled" -- whoever cancelled it (REGISTRY.cancel_for_tab,
            # stop_operation) already knows.
            if op.notify_on_completion and op.status != "cancelled":
                # After a grace period, and only if the model has not
                # collected the result itself by then. call_later keeps this
                # context, so the notice still reaches this tab's session.
                asyncio.get_running_loop().call_later(NOTIFY_GRACE_S, _notify_unless_collected, plugin_name, op)
            # Same "only if it was ever persisted" gating -- see
            # save_pending_operation's own call site below. Clears
            # regardless of tab_id being set; clear_pending_operation is a
            # safe no-op if nothing was ever saved for this operation_id.
            if op.notify_on_completion and op.tab_id:
                clear_pending_operation(WORKSPACE_DIR, op.tab_id, op.id)

    op.task = asyncio.create_task(run())
    log_event(f"plugin:{plugin_name}", "operation_started", tool=tool_name, operation_id=op.id)

    try:
        result = await asyncio.wait_for(asyncio.shield(op.task), timeout=FAST_PATH_TIMEOUT_S)
        duration_ms = round((time.monotonic() - op.started_at) * 1000, 1)
        log_event(f"plugin:{plugin_name}", "operation_done_fast", tool=tool_name, operation_id=op.id, duration_ms=duration_ms)
        REGISTRY.forget(op.id)
        return _with_note({"operation_id": op.id, "status": "done", "result": result}, memory_note)
    except asyncio.TimeoutError:
        if wait_to_end:
            return _with_note(await _wait_to_end(plugin_name, tool_name, op), memory_note)
        op.notify_on_completion = True
        # Per explicit instruction (2026-09-15): see durability.py's own
        # "per-tab in-flight background operations" section for why this
        # exists -- a full backend-process restart while this is still
        # running wipes OperationRegistry with zero trace; this is the
        # trace. Only when tab_id is actually known (a throwaway test
        # script's dispatched operation has no tab to recover for anyway).
        if op.tab_id:
            save_pending_operation(WORKSPACE_DIR, op.tab_id, op.id, tool_name, args)
        log_event(f"plugin:{plugin_name}", "operation_running", tool=tool_name, operation_id=op.id)
        # Per explicit instruction (2026-10-19): told right here, the one
        # moment it's actually relevant, rather than relying on a system-
        # prompt paragraph the model may not attend to -- engine_lifecycle.py's
        # own turn-conclusion code now hard-cancels any operation still
        # running for this tab the instant the turn genuinely ends, so an
        # operation walked away from here has no guarantee of ever finishing
        # unless the model either waits on it (check_operation_status) within
        # this same turn, or -- for anything actually meant to outlive the
        # turn -- hands it to the scheduler up front instead.
        note = (
            "This operation is still running and is NOT guaranteed to survive past your current turn -- if you "
            "don't plan to actively wait for it (check_operation_status) before you finish replying, it will be "
            "CANCELLED the moment this turn ends and its result will be lost. For anything you expect to "
            "genuinely outlive this turn (the user asked for something long-running/background), use "
            "schedule_reminder up front instead of just calling the tool and walking away."
        )
        return _with_note({"operation_id": op.id, "status": "running", "note": note}, memory_note)
    except Exception as exc:  # noqa: BLE001 -- op.status/op.error already set by run()
        duration_ms = round((time.monotonic() - op.started_at) * 1000, 1)
        log_event(f"plugin:{plugin_name}", "operation_error", tool=tool_name, operation_id=op.id, duration_ms=duration_ms, error=str(exc))
        REGISTRY.forget(op.id)
        # missing_key: plugins/loader.py's explain_missing_parameter turns it into words when it is a parameter of the tool.
        missing = {"missing_key": exc.args[0]} if isinstance(exc, KeyError) and exc.args else {}
        return _with_note({"operation_id": op.id, "status": "error", "error": str(exc), **missing}, memory_note)


def _record_finished_send(tab_id: str | None, tool_name: str, args: dict[str, Any]) -> None:
    """A send tool call has succeeded: the action goes into the action log (app/action_ledger.py) and, as a finished
    fact, into memory -- by code, so it never depends on the model remembering to. Never raises, never waits."""
    try:
        from app import action_ledger

        entry = action_ledger.append(tab_profile.state_dir(WORKSPACE_DIR, tab_id), tab_id, tool_name, args)
        if entry is None:
            return
        log_event("engine", "action_recorded", tab_id=tab_id, tool=tool_name, to=entry.get("to"), subject=entry.get("subject"))

        async def save() -> None:
            from app.plugins.memory_plugin import save_fact_from_code

            await save_fact_from_code(action_ledger.fact_text(entry), tab_id)

        asyncio.get_running_loop().create_task(save())
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "action_record_failed", tool=tool_name, error=str(exc)[:200])


def _tool_changes(plugin_tool: Any, tab_id: str | None) -> bool:
    """sw.tool.effect for this tool (kept per tool by small_model_engine._changes_something). Blocking: run on a thread."""
    from app.small_model_engine import _changes_something

    return _changes_something(plugin_tool.name, plugin_tool.description, plugin_tool.input_schema, tab_id)


def _with_note(envelope: dict[str, Any], memory_note: str | None) -> dict[str, Any]:
    """The memory reminder (memory_nudge.py) rides on the envelope; each
    engine appends it to the text the model reads."""
    if memory_note:
        envelope["memory_note"] = memory_note
    return envelope


async def _wait_to_end(plugin_name: str, tool_name: str, op: Operation) -> dict[str, Any]:
    """dispatch()'s wait_to_end case, past the fast-path window."""
    assert op.task is not None
    log_event(f"plugin:{plugin_name}", "operation_awaited", tool=tool_name, operation_id=op.id)
    try:
        result = await asyncio.shield(op.task)
    except asyncio.CancelledError:
        if not op.task.cancelled():
            raise  # the caller itself was cancelled, not the tool call
        REGISTRY.forget(op.id)
        log_event(f"plugin:{plugin_name}", "operation_cancelled_while_awaited", tool=tool_name, operation_id=op.id)
        return {"operation_id": op.id, "status": "cancelled"}
    except Exception as exc:  # noqa: BLE001 -- op.status/op.error already set by run()
        REGISTRY.forget(op.id)
        log_event(f"plugin:{plugin_name}", "operation_error", tool=tool_name, operation_id=op.id,
                  duration_ms=round((time.monotonic() - op.started_at) * 1000, 1), error=str(exc))
        return {"operation_id": op.id, "status": "error", "error": str(exc)}
    REGISTRY.forget(op.id)
    log_event(f"plugin:{plugin_name}", "operation_done_awaited", tool=tool_name, operation_id=op.id,
              duration_ms=round((time.monotonic() - op.started_at) * 1000, 1))
    return {"operation_id": op.id, "status": "done", "result": result}


async def wait_for_operation(op: Operation) -> None:
    """A status check's wait (CHECK_OPERATION_WAIT_S): returns as soon as the
    operation finishes, or when the wait is up with it still running."""
    if op.status == "running" and op.task is not None and not op.task.done():
        await asyncio.wait({op.task}, timeout=CHECK_OPERATION_WAIT_S)


def _operation_to_dict(op: Operation) -> dict[str, Any]:
    body: dict[str, Any] = {"operation_id": op.id, "status": op.status}
    if op.partial is not None:
        body["partial"] = op.partial
    if op.status == "done":
        body["result"] = op.result
    if op.status == "error":
        body["error"] = op.error
    return body


@sdk_tool(
    "check_operation_status",
    "Checks the status of a previously started long-running tool operation (one whose "
    "start returned status=\"running\" instead of \"done\"). Waits for it to finish, up to "
    f"{int(CHECK_OPERATION_WAIT_S)} seconds, so call it once and you get the final result "
    "as soon as there is one -- no need to call it again right away. Returns the current "
    "status (running/done/error/cancelled), any partial/intermediate data reported so far, "
    "and the final result once done.",
    {"operation_id": str},
)
async def check_operation_status(args: dict[str, Any]) -> dict[str, Any]:
    op = REGISTRY.get(args["operation_id"])
    if op is None:
        log_event("engine", "check_operation_status_unknown", operation_id=args["operation_id"])
        return {"content": [{"type": "text", "text": "Unknown or already-completed operation_id."}], "is_error": True}
    await wait_for_operation(op)
    body = _operation_to_dict(op)
    if op.status in ("done", "error", "cancelled"):
        log_event("engine", "check_operation_status_final", operation_id=op.id, tool=op.tool_name, status=op.status, error=op.error)
        op.collected = True
        REGISTRY.forget(op.id)
    body, images = split_media(body)
    from app import tool_output
    from app.workspace_dir import WORKSPACE_DIR
    text = tool_output.render(body, op.tool_name, WORKSPACE_DIR,
                              call_key=op.call_key if op.status == "done" else None, tab_id=op.tab_id)
    return {"content": [{"type": "text", "text": text}, *images]}


@sdk_tool(
    "stop_operation",
    "Cancels a previously started long-running tool operation by its operation_id.",
    {"operation_id": str},
)
async def stop_operation(args: dict[str, Any]) -> dict[str, Any]:
    op = REGISTRY.get(args["operation_id"])
    if op is None or op.task is None:
        log_event("engine", "stop_operation_unknown", operation_id=args["operation_id"])
        return {"content": [{"type": "text", "text": "Unknown or already-completed operation_id."}], "is_error": True}
    op.task.cancel()
    log_event("engine", "operation_cancelled", operation_id=op.id, tool=op.tool_name)
    return {"content": [{"type": "text", "text": f"Cancelled {args['operation_id']}."}]}


def _build_get_tool_instructions_tool(tool_instructions: dict[str, str]) -> SdkMcpTool[Any]:
    """Closes over this turn's tool_name -> detailed-usage-instructions
    map (built fresh per query() from every loaded plugin's own
    Plugin.usage_instructions -- see plugins/loader.py) so the model can
    pull a specific tool's full usage guidance ON DEMAND, as a real tool
    call, instead of it being auto-appended to every system prompt.
    Explicit architectural requirement (2026-09-09): the model always
    sees a general tool list with each tool's own short `description`
    (standard MCP field), but detailed "how to use this well" guidance is
    fetched only when the model actually asks for it -- keeps the system
    prompt itself small regardless of how many plugins are loaded."""

    @sdk_tool(
        "get_tool_instructions",
        "Fetches the detailed usage guidance for a specific tool by name (not every tool has any -- most "
        "are self-explanatory from their own short description alone). Call this when you're about to use "
        "a tool whose behavior/conventions/gotchas you're not fully sure of, or when a tool's own short "
        "description hints there's more nuance (e.g. \"see get_tool_instructions\"). Cheap to call, no side "
        "effects.",
        {"tool_name": str},
    )
    async def get_tool_instructions(args: dict[str, Any]) -> dict[str, Any]:
        tool_name = args["tool_name"]
        text = tool_instructions.get(tool_name)
        log_event("engine", "get_tool_instructions_called", tool_name=tool_name, found=text is not None)
        if text is None:
            return {"content": [{"type": "text", "text": f'No detailed usage instructions for "{tool_name}" -- its own short description is all there is.'}]}
        return {"content": [{"type": "text", "text": text}]}

    return get_tool_instructions


def _build_describe_own_backend_tool(own_plugins: list[dict[str, Any]]) -> SdkMcpTool[Any]:
    """Per explicit instruction (2026-09-18), after a real incident and a
    direct architectural correction: Caroline is a product installed on
    many different machines, each with its own, potentially completely
    different set of independently-registered MCP servers -- nothing
    about any SPECIFIC external server name can ever be hardcoded
    anywhere in this codebase (a prior attempt at exactly that, naming
    caroline-browser/caroline-voice/caroline-screen-video directly in
    policies.py and chat_session.py's disallowed_tools, was explicitly
    rejected as the wrong shape of fix -- the same rewrite-it-again
    anti-pattern every time some OTHER machine's install turns out to
    have yet another stale external server registered).

    The general fix: this tool is THE single source of truth for "what's
    mine" -- built fresh every turn (own_plugins, passed in by
    plugins/loader.py's build_mcp_servers(), reflects THIS install's
    actual current plugin set, discovered dynamically via
    discover_plugins(), never a fixed list) so Caroline can always tell
    her own backend-provided tools apart from anything else she might see
    (an external MCP server registered independently of this backend,
    which varies install to install and this backend has no way to know
    about ahead of time), on demand, without any name ever needing to be
    written down in advance -- see prefer_own_backend_tools_instruction
    (policies.py), which points at this tool instead of naming anything
    itself."""

    @sdk_tool(
        "describe_own_backend",
        "Returns a live, authoritative description of your own backend right now, on this exact install -- "
        "which plugins/tools it currently provides. Call this whenever you're unsure whether a specific tool "
        "belongs to your own backend or comes from somewhere else (a separately/independently-registered MCP "
        "server, which varies from machine to machine), or when the user asks about your own architecture, "
        "setup, or capabilities.",
        {},
    )
    async def describe_own_backend(args: dict[str, Any]) -> dict[str, Any]:
        log_event("engine", "describe_own_backend_called", plugin_count=len(own_plugins))
        body = {
            "architecture": (
                "You run on a Python backend with a plugin system. Every plugin is exposed to you as its own "
                "MCP server, named \"caroline-<plugin-name>\" (see \"plugins\" below for the exact current "
                "list, name and tools included) -- rebuilt fresh from this backend's actual plugin set on "
                "every turn, so this is always accurate for right now, not something memorized or stale. Any "
                "OTHER MCP server you can see that is NOT in this list comes from somewhere else entirely -- "
                "registered independently of this backend, on this specific machine, outside this backend's "
                "knowledge or control, and not guaranteed to even be working. Whenever a task can be done by "
                "a tool listed here, always prefer it over a same-purpose tool from an unlisted server, even "
                "if the other one looks more convenient, is already connected, or seems more familiar."
            ),
            "plugins": own_plugins,
        }
        return {"content": [{"type": "text", "text": str(body)}]}

    return describe_own_backend


def build_operations_mcp_server(tool_instructions: dict[str, str] | None = None, own_plugins: list[dict[str, Any]] | None = None) -> McpServerConfig:
    """The generic operation-control tools (check_operation_status/
    stop_operation) plus get_tool_instructions and describe_own_backend,
    registered ONCE at the engine level (not per plugin) -- every plugin
    tool call goes through dispatch() above, which is what makes the
    first two apply universally; get_tool_instructions/describe_own_backend
    are built fresh per call here since they need this turn's actual
    tool_instructions/own_plugins data (see plugins/loader.py's
    build_mcp_servers(), which computes both from discover_plugins())."""
    tools = [
        check_operation_status, stop_operation,
        _build_get_tool_instructions_tool(tool_instructions or {}),
        _build_describe_own_backend_tool(own_plugins or []),
    ]
    return create_sdk_mcp_server(name="operations", tools=tools)
