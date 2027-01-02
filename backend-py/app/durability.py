"""Ports backend/src/durability.ts -- survives a FULL app restart (not just
the in-process watchdog restart ChatSession's own failure handling replays
from memory): if Caroline's process gets closed or crashes while a turn is
still in flight, everything in the ChatSession object is lost, but the
user's message may already be sitting in the conversation with no reply.
Persisted here so the next process lifetime can notice and proactively
finish it instead of leaving it dangling.

Three per-tab files under workspaceDir: tab-session-<id>.json (resume id),
pending-turn-<id>.json (a not-yet-answered turn, read-only peek -- see
peek_pending_turn's own docstring for why never delete-on-read), and
tab-continuity-<id>.json (the continuity-archive pointer, written only by
ChatSession's own reset-unrecoverable-session path).
"""

from __future__ import annotations

import json
import time
import re
from dataclasses import dataclass
from pathlib import Path

from app.logging_setup import log_event


def _sanitize_tab_id(tab_id: str) -> str:
    """Keeps a caller-supplied tabId (ultimately from a WS query string)
    from escaping the workspace dir."""
    sanitized = re.sub(r"[^a-zA-Z0-9_-]", "_", tab_id)
    return sanitized or "default"


def claude_project_dir(workspace_dir: str) -> Path:
    """Matches Claude Code's own project-dir slugging: every character that
    isn't an ASCII letter or digit becomes '-', one-for-one. Used to locate a
    session's .jsonl transcript directly on disk.

    Used to replace only ':' and path separators, which only matched the CLI
    for paths without other punctuation. Confirmed live (2026-10-22, Linux
    test box): the CLI turned "/home/caroline/slug probe/a_b.c" into
    "-home-caroline-slug-probe-a-b-c", so on Linux, whose default workspace is
    under ~/.local, Caroline looked for every transcript in a directory that
    doesn't exist. Same failure on Windows for any path with a space, dot or
    underscore in it."""
    from app.claude_home import claude_config_dir, project_slug

    return claude_config_dir(workspace_dir) / "projects" / project_slug(workspace_dir)


# edition:cut openai transcripts
def openai_transcripts_dir(workspace_dir: str) -> Path:
    """workspace/openai-transcripts/ -- the conversation log of tabs answered
    by the OpenAI engine, in the same JSONL shape Claude Code writes, so every
    history reader works on it unchanged (see session_transcript_path)."""
    return Path(workspace_dir) / "openai-transcripts"


def session_transcript_path(workspace_dir: str, session_id: str) -> Path:
    """Where a session's transcript lives: an OpenAI thread's own log if one
    exists under that id, else Claude Code's file. Ids never collide across
    engines (Claude session ids and Codex thread ids are distinct UUIDs)."""
    own = openai_transcripts_dir(workspace_dir) / f"{session_id}.jsonl"
    return own if own.exists() else claude_project_dir(workspace_dir) / f"{session_id}.jsonl"


# edition:end
#ic| def session_transcript_path(workspace_dir: str, session_id: str) -> Path:
#ic|     """Where a session's transcript lives (the project-dir layout every tab's history uses)."""
#ic|     return claude_project_dir(workspace_dir) / f"{session_id}.jsonl"
#ic| 
#ic| 
def dehydrated_dir(workspace_dir: str) -> Path:
    """workspace/dehydrated/ -- where the PreCompact hook copies a
    pre-compaction transcript so earlier context stays recoverable, and
    where main.py's expand_dehydrated_ref serves files back from. Exported
    so that handler can validate a requested path is really inside it."""
    return Path(workspace_dir) / "dehydrated"


# --- pending turn (crash-mid-turn recovery) --------------------------------

@dataclass
class PendingTurn:
    text: str
    attachments: list
    submitted_at_iso: str
    # The user's own request, not a nudge (2026-11-01, per explicit instruction: a resumed real request has its narrator --
    # confirmed live, it was resumed as a proactive turn and ran 8 minutes in silence). A file from before this field: True,
    # since a nudge never overwrites the user's pending turn (turn_submission.py, issue #3).
    is_real_user: bool = True
    # The turn was the owner's work, be it his own message or her note that goes on with it: its narrator speaks (2027-01-02).
    owner_work: bool = True


def _pending_turn_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"pending-turn-{_sanitize_tab_id(tab_id)}.json"


def _after_stop_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"after-stop-{_sanitize_tab_id(tab_id)}.json"


def save_after_stop(workspace_dir: str, tab_id: str, latched: bool, kept: list) -> None:
    """The owner's Stop and what is kept for his next message (stop_control._latch_owner_stop) outlive a restart
    (2026-12-28). Nothing to keep and no Stop holding: the file goes."""
    path = _after_stop_path(workspace_dir, tab_id)
    try:
        if not latched and not kept:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"latched": latched, "kept": [[t, a] for t, a in kept]}, indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001 -- logged; the session keeps its state in memory either way
        log_event("engine", "save_after_stop_failed", tab_id=tab_id, error=str(exc))


def load_after_stop(workspace_dir: str, tab_id: str) -> tuple[bool, list]:
    """(latched, kept) as saved by save_after_stop; (False, []) when there is nothing."""
    path = _after_stop_path(workspace_dir, tab_id)
    try:
        if not path.exists():
            return False, []
        data = json.loads(path.read_text(encoding="utf-8"))
        kept = [(str(t or ""), list(a or [])) for t, a in data.get("kept") or []]
        return bool(data.get("latched")), kept
    except Exception as exc:  # noqa: BLE001 -- a broken file must not keep the tab from starting
        log_event("engine", "load_after_stop_failed", tab_id=tab_id, error=str(exc))
        return False, []


def _merged_with_unanswered(workspace_dir: str, tab_id: str, text: str, attachments: list) -> tuple[str, list]:
    """A real message that comes while an earlier real one is still unanswered joins it instead of replacing it
    (2026-12-01: a task with its screenshot, then "Действуй по задаче с Давидом", then "Делай" -- after the restart only
    "Делай" was left). The same text saved again (the merge window saves, then submit() saves) replaces itself."""
    earlier = peek_pending_turn(workspace_dir, tab_id)
    if earlier is None or not earlier.is_real_user:
        return text, list(attachments or [])
    old = unwrap_resume_note(earlier.text)
    if not old or text == old or text.startswith(old) or old.endswith(text):
        merged_text = text if len(text) >= len(old) else old
    else:
        merged_text = f"{old}\n\n{text}"
    seen = {json.dumps(a, sort_keys=True, default=str) for a in earlier.attachments}
    merged = list(earlier.attachments) + [a for a in attachments or [] if json.dumps(a, sort_keys=True, default=str) not in seen]
    return merged_text, merged


def save_pending_turn(workspace_dir: str, tab_id: str, text: str, attachments: list, is_real_user: bool = True,
                      owner_work: bool | None = None) -> None:
    from datetime import datetime, timezone
    if is_real_user:
        text, attachments = _merged_with_unanswered(workspace_dir, tab_id, text, attachments)
    turn = {"text": text, "attachments": attachments, "submittedAtIso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "isRealUser": is_real_user, "ownerWork": is_real_user if owner_work is None else owner_work}
    try:
        path = _pending_turn_path(workspace_dir, tab_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(turn, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        # Best-effort -- worst case this specific restart doesn't
        # auto-resume, but that must be visible in the log, not silently
        # swallowed.
        log_event("engine", "save_pending_turn_failed", tab_id=tab_id, error=str(exc))


_RESUME_NOTE_PREFIX = "[Caroline was restarted (app closed or crashed) while still working on this, and it was never finished or answered:"
_RESUME_NOTE_SUFFIX = '"\n\nResume it now and answer the user'


def unwrap_resume_note(text: str) -> str:
    """Strips main.py's "[Caroline was restarted ... never finished or answered:
    "<the real text>" ... Resume it now ...]" wrapper -- as many layers deep as
    there are (2026-09-23, live incident: every restart used to re-save the
    already-wrapped text as the pending turn, so N restarts produced N nested
    wrappers burying the user's actual words at the bottom, and the model
    mistook the whole thing for internal machinery and answered a silent
    [[NO_UPDATE]]). Returns the innermost real text; a text with no wrapper is
    returned unchanged."""
    while text.startswith(_RESUME_NOTE_PREFIX):
        start = text.find('"', len(_RESUME_NOTE_PREFIX))
        end = text.rfind(_RESUME_NOTE_SUFFIX)
        if start == -1 or end <= start:
            break
        text = text[start + 1:end]
    return text


def clear_pending_turn(workspace_dir: str, tab_id: str) -> None:
    try:
        _pending_turn_path(workspace_dir, tab_id).unlink(missing_ok=True)
    except Exception as exc:
        log_event("engine", "clear_pending_turn_failed", tab_id=tab_id, error=str(exc))


def forget_unfinished_work(workspace_dir: str, tab_id: str) -> None:
    """Drops everything a restart or reconnect would take up again: the unfinished turn, the lost operations, the waiting retries."""
    clear_pending_turn(workspace_dir, tab_id)
    for op in peek_pending_operations(workspace_dir, tab_id):
        clear_pending_operation(workspace_dir, tab_id, op["operation_id"])
    clear_pending_api_retry(workspace_dir, tab_id)
    clear_pending_one_shot_followup(workspace_dir, tab_id)


def peek_pending_turn(workspace_dir: str, tab_id: str) -> PendingTurn | None:
    """Read-only -- does NOT delete the file. A previous delete-on-read
    version lost the user's unanswered message permanently during a run
    of quick kill-and-restart cycles (a process could read-and-delete,
    then itself get killed before any WS client connected to receive the
    injection). Deletion isn't this function's job: the eventual resume
    message is itself submitted like any other turn, which calls
    save_pending_turn() again (overwriting this file) and
    clear_pending_turn() normally once that turn completes -- the same
    safety net keeps covering the resume attempt itself if IT also gets
    interrupted."""
    path = _pending_turn_path(workspace_dir, tab_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return PendingTurn(text=data["text"], attachments=data.get("attachments") or [], submitted_at_iso=data.get("submittedAtIso", ""),
                           is_real_user=bool(data.get("isRealUser", True)),
                           owner_work=bool(data.get("ownerWork", data.get("isRealUser", True))))
    except Exception as exc:
        log_event("engine", "peek_pending_turn_failed", tab_id=tab_id, error=str(exc))
        return None


# --- per-tab in-flight background operations, for restart recovery -------
# Per explicit instruction (2026-09-15, "Кэролайн регулярно теряет фоновых
# агентов" -> agreed follow-up fix): app/operations.py's OperationRegistry
# is pure in-memory, process-scoped -- a genuine full backend-process
# restart (crash, a forced relaunch, an in-place update) wipes it
# completely, with zero trace, for ANY operation that had already left
# dispatch()'s fast path. pending-turn-<id>.json alone doesn't cover this:
# it only fires when the TRIGGERING turn itself is still unanswered at
# restart time, but the confirmed live incident (an 8-mailbox cleanup the
# model explicitly promised to report back on) had already replied to the
# user and moved on -- the turn was "done" from the SDK's own perspective,
# only the background operation itself was still running. This is a
# SEPARATE small durability file, one per tab, a dict of operation_id ->
# {tool_name, startedAtIso} for every operation currently past the fast
# path -- written by operations.py's dispatch() when an operation goes
# slow, cleared when it actually finishes (see run()'s own completion).
# Anything still in this file when a tab's session first connects in a
# NEW process lifetime is, by construction, stale (a live process's own
# OperationRegistry would already be tracking it) -- main.py's WS handler
# peeks it the same way it already peeks pending-turn and injects a
# recovery nudge, mirroring that exact pattern.


def _pending_operations_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"pending-operations-{_sanitize_tab_id(tab_id)}.json"


def _load_pending_operations(workspace_dir: str, tab_id: str) -> dict:
    path = _pending_operations_path(workspace_dir, tab_id)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log_event("engine", "load_pending_operations_failed", tab_id=tab_id, error=str(exc))
        return {}


def save_pending_operation(workspace_dir: str, tab_id: str, operation_id: str, tool_name: str, args: dict | None = None) -> None:
    from datetime import datetime, timezone

    try:
        operations = _load_pending_operations(workspace_dir, tab_id)
        operations[operation_id] = {
            "toolName": tool_name,
            "args": args or {},
            "startedAtIso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        path = _pending_operations_path(workspace_dir, tab_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(operations, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        # Best-effort -- worst case this specific operation isn't covered
        # by restart recovery, but that must be visible in the log, not
        # silently swallowed.
        log_event("engine", "save_pending_operation_failed", tab_id=tab_id, operation_id=operation_id, error=str(exc))


def clear_all_pending_operations(workspace_dir: str, tab_id: str) -> None:
    """The owner's Stop: no background operation of the tab is recovered after a restart."""
    try:
        _pending_operations_path(workspace_dir, tab_id).unlink(missing_ok=True)
    except Exception as exc:
        log_event("engine", "clear_all_pending_operations_failed", tab_id=tab_id, error=str(exc))


def clear_pending_operation(workspace_dir: str, tab_id: str, operation_id: str) -> None:
    try:
        operations = _load_pending_operations(workspace_dir, tab_id)
        if operation_id not in operations:
            return
        del operations[operation_id]
        path = _pending_operations_path(workspace_dir, tab_id)
        if operations:
            path.write_text(json.dumps(operations, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
    except Exception as exc:
        log_event("engine", "clear_pending_operation_failed", tab_id=tab_id, operation_id=operation_id, error=str(exc))


# --- action-boundary tracking state (2026-10-18) --------------------------
# Per explicit instruction (the action-boundary spec's own point 5, "at most
# 5 operations, LRU eviction") and the user's explicit choice that this
# state survive a full backend restart (unlike pending_unapproved_action's
# own in-memory-only durability class): one small file per tab, same shape
# as pending-operations-<id>.json. Written on every ActionRegistry mutation
# (open/approve/revoke/close/evict) by whoever made it; loaded once, in
# ChatSession.__init__, into a fresh ActionRegistry via
# ActionRegistry.from_wire.

def _action_state_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"actions-{_sanitize_tab_id(tab_id)}.json"


def save_action_state(workspace_dir: str, tab_id: str, rows: list[dict]) -> None:
    try:
        path = _action_state_path(workspace_dir, tab_id)
        if not rows:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        log_event("engine", "save_action_state_failed", tab_id=tab_id, error=str(exc))


def load_action_state(workspace_dir: str, tab_id: str) -> list[dict]:
    path = _action_state_path(workspace_dir, tab_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:
        log_event("engine", "load_action_state_failed", tab_id=tab_id, error=str(exc))
        return []


def clear_action_state(workspace_dir: str, tab_id: str) -> None:
    try:
        _action_state_path(workspace_dir, tab_id).unlink(missing_ok=True)
    except Exception as exc:
        log_event("engine", "clear_action_state_failed", tab_id=tab_id, error=str(exc))


# --- pending API retry / one-shot followup check, for restart recovery ----
# Per explicit instruction (2026-10-12, "Почему вкладка 4 не продолжила
# задачу?" -- a real live incident): chat_session.py's _schedule_api_retry
# and _schedule_one_shot_followup_check each arm a plain asyncio timer
# (loop.call_later) to re-poke a turn that was blocked by a rate limit/
# usage cap -- pure in-memory state, same gap pending-turn/pending-
# operations above already closed for OTHER kinds of in-flight work. A
# full app restart while one of these timers is still pending (confirmed
# live: it landed mid-wait during an unrelated app restart for an
# unrelated install) loses the timer completely -- the tab reconnects,
# finishes its own ordinary startup, and simply goes idle, because nothing
# remembers a retry was ever owed. Same shape as pending-operations: saved
# the moment a timer is armed, cleared the moment it's disarmed for ANY
# reason (fired, cancelled by Stop, or made moot by a genuine recovery --
# see chat_session.py's own _clear_api_retry_timer/
# _clear_one_shot_followup_timer, the one place each of these is cleared
# from, so callers never have to remember to clear the durability file
# themselves).


@dataclass
class PendingRetry:
    reason: str
    is_voice: bool
    scheduled_at_iso: str


def _pending_api_retry_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"pending-api-retry-{_sanitize_tab_id(tab_id)}.json"


def save_pending_api_retry(workspace_dir: str, tab_id: str, reason: str, is_voice: bool) -> None:
    from datetime import datetime, timezone
    try:
        path = _pending_api_retry_path(workspace_dir, tab_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"reason": reason, "isVoice": is_voice, "scheduledAtIso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        log_event("engine", "save_pending_api_retry_failed", tab_id=tab_id, error=str(exc))


def clear_pending_api_retry(workspace_dir: str, tab_id: str) -> None:
    try:
        _pending_api_retry_path(workspace_dir, tab_id).unlink(missing_ok=True)
    except Exception as exc:
        log_event("engine", "clear_pending_api_retry_failed", tab_id=tab_id, error=str(exc))


def peek_pending_api_retry(workspace_dir: str, tab_id: str) -> PendingRetry | None:
    """Read-only, same "deletion isn't this function's job" reasoning as
    peek_pending_turn/peek_pending_operations -- the caller clears it
    (clear_pending_api_retry) only once the recovery nudge has actually
    been injected."""
    path = _pending_api_retry_path(workspace_dir, tab_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return PendingRetry(reason=data.get("reason", ""), is_voice=bool(data.get("isVoice")), scheduled_at_iso=data.get("scheduledAtIso", ""))
    except Exception as exc:
        log_event("engine", "peek_pending_api_retry_failed", tab_id=tab_id, error=str(exc))
        return None


def _pending_one_shot_followup_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"pending-one-shot-followup-{_sanitize_tab_id(tab_id)}.json"


def save_pending_one_shot_followup(workspace_dir: str, tab_id: str, reason: str, is_voice: bool) -> None:
    from datetime import datetime, timezone
    try:
        path = _pending_one_shot_followup_path(workspace_dir, tab_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"reason": reason, "isVoice": is_voice, "scheduledAtIso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception as exc:
        log_event("engine", "save_pending_one_shot_followup_failed", tab_id=tab_id, error=str(exc))


def clear_pending_one_shot_followup(workspace_dir: str, tab_id: str) -> None:
    try:
        _pending_one_shot_followup_path(workspace_dir, tab_id).unlink(missing_ok=True)
    except Exception as exc:
        log_event("engine", "clear_pending_one_shot_followup_failed", tab_id=tab_id, error=str(exc))


def peek_pending_one_shot_followup(workspace_dir: str, tab_id: str) -> PendingRetry | None:
    path = _pending_one_shot_followup_path(workspace_dir, tab_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return PendingRetry(reason=data.get("reason", ""), is_voice=bool(data.get("isVoice")), scheduled_at_iso=data.get("scheduledAtIso", ""))
    except Exception as exc:
        log_event("engine", "peek_pending_one_shot_followup_failed", tab_id=tab_id, error=str(exc))
        return None


def peek_pending_operations(workspace_dir: str, tab_id: str) -> list[dict]:
    """Read-only -- does NOT delete the file (same reasoning as
    peek_pending_turn's own docstring: deletion isn't this function's
    job). Returns a list of {operation_id, tool_name, args, started_at_iso}.
    `args` (2026-10-03) is the actual tool-call arguments (e.g. the real
    command for run_command) -- without it, a restart-recovery nudge could
    only say SOME unnamed command ran, never what it actually was, which
    confirmed live made it useless to both the model and the user."""
    operations = _load_pending_operations(workspace_dir, tab_id)
    return [
        {
            "operation_id": op_id,
            "tool_name": entry.get("toolName", "?"),
            "args": entry.get("args", {}),
            "started_at_iso": entry.get("startedAtIso", ""),
        }
        for op_id, entry in operations.items()
    ]


# --- per-tab Claude session id, for resume: instead of continue: true -----
# continue:true always resumes "the most recent session for this cwd" --
# fine for a single conversation, but with multiple independent tabs
# sharing one workspace/cwd, every tab's continue:true would race to
# resume the SAME most-recent thread. Each tab instead gets resume:<its
# own stored session id>, captured from the SDK's own session_id field.

def _tab_session_id_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"tab-session-{_sanitize_tab_id(tab_id)}.json"


# edition:cut openai thread id
# One file per tab holds the resume id of EACH engine that has run in it
# ("sessionId" = the Claude session, "openaiThreadId" = the Codex thread), so
# switching a tab between engines never loses either conversation.
# "sw": a Codex thread of SW mode (app/sw_codex.py). A thread keeps the provider it was made under, so a SW thread is never resumed by
# the person's own Codex (or the other way round): a ChatGPT thread asked for a DeepSeek model answers "not supported when using
# Codex with a ChatGPT account" (2026-12-19, the first day of SW on Codex).
_SESSION_KEY = {"claude": "sessionId", "openai": "openaiThreadId", "sw": "swThreadId"}


# edition:end
#ic| _SESSION_KEY = {"claude": "sessionId"}  # "claude" is only the storage key of the tab's session id
#ic| 
#ic| 
def _read_tab_session_file(workspace_dir: str, tab_id: str) -> dict:
    from app import file_mirror

    text = file_mirror.read_text(_tab_session_id_path(workspace_dir, tab_id))   # in the loop: from memory (plan 1d)
    if text is None:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        log_event("engine", "load_tab_session_id_failed", tab_id=tab_id, error=str(exc))
        return {}


def load_tab_session_id(workspace_dir: str, tab_id: str, engine: str = "claude") -> str | None:
    return _read_tab_session_file(workspace_dir, tab_id).get(_SESSION_KEY[engine])


def save_tab_session_id(workspace_dir: str, tab_id: str, session_id: str, engine: str = "claude") -> None:
    try:
        path = _tab_session_id_path(workspace_dir, tab_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _read_tab_session_file(workspace_dir, tab_id)
        data[_SESSION_KEY[engine]] = session_id
        text = json.dumps(data, indent=2) + "\n"
        path.write_text(text, encoding="utf-8")
        from app import file_mirror

        file_mirror.note_written(path, text)
    except Exception as exc:
        log_event("engine", "save_tab_session_id_failed", tab_id=tab_id, error=str(exc))


def clear_tab_session_id(workspace_dir: str, tab_id: str, engine: str | None = "claude") -> None:
    """The next runLoop iteration for this tab omits `resume` from its
    query() options, so the SDK starts a genuinely new session instead of
    resuming anything. Used by compaction's backoff path and by
    reset-unrecoverable-session. engine=None clears every engine's id (a full
    tab wipe)."""
    try:
        from app import file_mirror

        path = _tab_session_id_path(workspace_dir, tab_id)
        if engine is None:
            path.unlink(missing_ok=True)
            file_mirror.note_removed(path)
            return
        data = _read_tab_session_file(workspace_dir, tab_id)
        if data.pop(_SESSION_KEY[engine], None) is None:
            return
        if data:
            text = json.dumps(data, indent=2) + "\n"
            path.write_text(text, encoding="utf-8")
            file_mirror.note_written(path, text)
        else:
            path.unlink(missing_ok=True)
            file_mirror.note_removed(path)
    except Exception as exc:
        log_event("engine", "clear_tab_session_id_failed", tab_id=tab_id, error=str(exc))


# --- per-tab continuity-archive pointer ------------------------------------
# Read fresh into EVERY query()'s own systemPrompt for as long as it's set
# -- a real, standing instruction for the whole session's lifetime, not a
# single message that scrolls out of attention (a one-shot version of this
# caused a confirmed-live incident: the model flatly denied having just
# done something from a few turns back in a fresh session it had no other
# reason to reconsider).

def _tab_continuity_archive_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"tab-continuity-{_sanitize_tab_id(tab_id)}.json"


def load_tab_continuity_archive(workspace_dir: str, tab_id: str) -> str | None:
    path = _tab_continuity_archive_path(workspace_dir, tab_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        archive_path = data.get("archivePath")
        # A pointer to a file that no longer exists (an archive pruned as
        # redundant, deleted by hand) is worse than no pointer: the system
        # prompt would send the model to read something that isn't there.
        if archive_path and not Path(archive_path).exists():
            log_event("engine", "tab_continuity_archive_missing", tab_id=tab_id, archive_path=archive_path)
            return None
        return archive_path
    except Exception as exc:
        log_event("engine", "load_tab_continuity_archive_failed", tab_id=tab_id, error=str(exc))
        return None


def save_tab_continuity_archive(workspace_dir: str, tab_id: str, archive_path: str) -> None:
    try:
        path = _tab_continuity_archive_path(workspace_dir, tab_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"archivePath": archive_path}, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        log_event("engine", "save_tab_continuity_archive_failed", tab_id=tab_id, error=str(exc))


def clear_tab_continuity_archive(workspace_dir: str, tab_id: str) -> None:
    try:
        _tab_continuity_archive_path(workspace_dir, tab_id).unlink(missing_ok=True)
    except Exception as exc:
        log_event("engine", "clear_tab_continuity_archive_failed", tab_id=tab_id, error=str(exc))


# --- per-tab chat mode (claude vs sw), user-facing Settings toggle ---------
# Per explicit instruction (2026-09-14): each tab independently picks which
# backend answers its real turns -- "claude" (the full Claude Agent SDK,
# submit()) or "sw" (the small-model/Camerlengo path billed through the
# SquirrelWisdom PIA wallet, run_small_model_turn()). Defaults to "claude"
# for every tab; see subscription_mode.py's chat_mode_eligible() for the
# gating (a paid SW balance; no Claude subscription needed) that decides
# whether "sw" can be SET at all -- this module only persists whatever was
# already validated, same file-per-tab shape as tab-session-<id>.json etc.

def _chat_mode_path(workspace_dir: str, tab_id: str) -> Path:
    return Path(workspace_dir) / f"chat-mode-{_sanitize_tab_id(tab_id)}.json"


# edition:cut claude-openai chat mode
def has_chat_mode(workspace_dir: str, tab_id: str) -> bool:
    """Whether this tab's mode was ever chosen (by the user or by
    ChatSession's default-to-sw-without-Claude rule), as opposed to falling
    back to load_chat_mode's "claude" default."""
    return _chat_mode_path(workspace_dir, tab_id).exists()


# Redesign (2026-11-10): the hang/compaction/narration checks of EVERY tab call this every few seconds from the
# asyncio loop thread, and each call was an exists() + read_text() on the disk. The loop-stall sampler caught the loop
# standing in exactly these calls. The mode only changes through save_chat_mode (same process), so the answer is
# kept in memory; the short TTL only covers a file edited by hand.
_CHAT_MODE_TTL_S = 20.0
_chat_mode_cache: dict[tuple[str, str], tuple[float, str]] = {}


def load_chat_mode(workspace_dir: str, tab_id: str) -> str:
    key = (str(workspace_dir), tab_id)
    hit = _chat_mode_cache.get(key)
    now = time.monotonic()
    if hit is not None and now - hit[0] < _CHAT_MODE_TTL_S:
        return hit[1]
    mode = _read_chat_mode(workspace_dir, tab_id)
    _chat_mode_cache[key] = (now, mode)
    return mode


def _read_chat_mode(workspace_dir: str, tab_id: str) -> str:
    from app.phone import ON_PHONE  # a phone has no Claude: its tabs are SW unless set to OpenAI

    fallback = "sw" if ON_PHONE else "claude"
    path = _chat_mode_path(workspace_dir, tab_id)
    if not path.exists():
        return fallback
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        mode = data.get("mode")
        if ON_PHONE and mode == "claude":
            return fallback
        return mode if mode in ("claude", "sw", "openai") else fallback
    except Exception as exc:
        log_event("engine", "load_chat_mode_failed", tab_id=tab_id, error=str(exc))
        return fallback


def save_chat_mode(workspace_dir: str, tab_id: str, mode: str) -> None:
    try:
        path = _chat_mode_path(workspace_dir, tab_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mode": mode}, indent=2) + "\n", encoding="utf-8")
        _chat_mode_cache[(str(workspace_dir), tab_id)] = (time.monotonic(), mode)
    except Exception as exc:
        log_event("engine", "save_chat_mode_failed", tab_id=tab_id, error=str(exc))


# edition:end
#ic| def has_chat_mode(workspace_dir: str, tab_id: str) -> bool:
#ic|     return True  # the IntelliCat edition has one answer source
#ic| 
#ic| 
#ic| def load_chat_mode(workspace_dir: str, tab_id: str) -> str:
#ic|     return "sw"
#ic| 
#ic| 
#ic| def save_chat_mode(workspace_dir: str, tab_id: str, mode: str) -> None:
#ic|     return None
#ic| 
#ic| 
# edition:cut claude cli session migration
def find_most_recent_claude_session_id(workspace_dir: str) -> str | None:
    """One-time migration for users upgrading from pre-multi-tab Caroline:
    reads Claude Code's own session transcript directory for this
    workspace directly off disk and returns the most recently modified
    one's id, mirroring what continue:true would have picked. Never
    raises -- worst case the caller just falls through to starting fresh."""
    try:
        project_dir = claude_project_dir(workspace_dir)
        if not project_dir.exists():
            return None
        best: tuple[str, float] | None = None
        for entry in project_dir.iterdir():
            if entry.suffix != ".jsonl":
                continue
            mtime = entry.stat().st_mtime
            if best is None or mtime > best[1]:
                best = (entry.stem, mtime)
        return best[0] if best else None
    except Exception as exc:
        log_event("engine", "find_most_recent_claude_session_id_failed", workspace_dir=workspace_dir, error=str(exc))
        return None


# edition:end
# --- dynamic block on foreign tools that duplicate one of Caroline's own ---

# Per explicit, categorical instruction (2026-09-22): NO hardcoded list of
# any kind -- not server names, not capability keywords, not a one-time
# "known legacy names" migration list either -- as a method for solving
# this or any other problem. A list is only ever correct at the moment
# it's written; a new MCP server (own or foreign) added later silently
# stops being covered, with no signal that the list is now wrong. An
# EARLIER version of this fix hardcoded a keyword-per-plugin mapping (e.g.
# "appbrowser" -> "browser") and, briefly, a one-time list of legacy
# server names to clean up -- both rejected outright, the keyword mapping
# for the same structural reason.
#
# The real fix: confirmed live (2026-09-22, an isolated probe against the
# bundled claude.exe, nothing to do with Caroline's own running process)
# that the CLI's own "system"/"init" message -- already read by
# ChatSession's own run loop, see its "tools" field -- carries the EXACT,
# fully-qualified name of every tool available THIS session, own and
# foreign alike (e.g. "mcp__caroline-notes__notes_login",
# "mcp__windows-mouse__click_mouse"). That's real, live, always-current
# ground truth for "what exists and what's it called" -- no need to guess
# a server's purpose from its name at all. A foreign tool whose BARE name
# (after its own "mcp__<server>__" prefix) is IDENTICAL to one of
# Caroline's own tools' bare names is, by definition, meant for the exact
# same job -- exact equality, not a keyword/substring guess, so nothing
# about matching is hardcoded either.
#
# Bootstrap note: the very first query() of a process lifetime hasn't seen
# an init message yet, so it can't know what foreign tools exist before
# connecting (disallowed_tools has to be set before that). Cached to disk
# (see save_discovered_foreign_tool_overlap/load_discovered_foreign_tool_
# overlap below) so this only ever lags by one query, including across a
# full app restart -- never a fixed list, always what was actually last
# observed on the wire.

def _tool_names_overlap(a: str, b: str) -> bool:
    """Symmetric substring containment, not exact equality -- confirmed live
    (2026-09-22) that Caroline's own tool names don't always match a
    same-purpose foreign tool's name exactly: her embedded browser plugin's
    own tools are "app_browser_click"/"app_browser_navigate"/... (an "app_"
    prefix distinguishing them from a generic browser-automation server's
    "browser_click"/"browser_navigate") while her mouse/keyboard/screenshot
    plugins happen to use the exact same bare names as their generic
    counterparts. Containment in either direction catches both shapes with
    one generic rule -- no naming-convention table, no per-plugin mapping,
    nothing that goes stale as tools are renamed or added. Length-guarded
    so two totally unrelated but short names (say "time" as a substring of
    some unrelated longer name) can't false-positive on each other -- the
    threshold is a generic property of string-matching noise, not a lookup
    keyed by any specific name."""
    if len(a) < 6 or len(b) < 6:
        return a == b
    return a in b or b in a


def compute_foreign_tool_overlap(all_tool_names: list[str], own_server_names: set[str]) -> list[str]:
    """Pure function: given the exact flat tool-name list from a real init
    message's own "tools" field, and the set of server names THIS backend's
    own build_mcp_servers() just registered for this query (its return
    value's own keys -- see that function's docstring for why that's the
    one source of truth for "what's mine"), returns every foreign tool's
    fully-qualified name whose bare name overlaps (see _tool_names_overlap)
    one of Caroline's own tools' bare names. A tool with no "mcp__" prefix
    at all (a CLI built-in like Bash/Read) is never foreign in the relevant
    sense here -- skipped, not a server Caroline could have "her own"
    equivalent MCP server for anyway."""
    own_bare_names: set[str] = set()
    foreign: dict[str, str] = {}  # bare_name -> fully-qualified name, first one wins for dedup
    for qualified in all_tool_names:
        if not qualified.startswith("mcp__"):
            continue
        rest = qualified[len("mcp__"):]
        if "__" not in rest:
            continue
        server_name, bare_name = rest.split("__", 1)
        if server_name in own_server_names:
            own_bare_names.add(bare_name)
        else:
            foreign.setdefault(bare_name, qualified)
    return [
        qualified for bare_name, qualified in foreign.items()
        if any(_tool_names_overlap(bare_name, own_name) for own_name in own_bare_names)
    ]


def _foreign_tool_overlap_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "discovered-foreign-tool-overlap.json"


def save_discovered_foreign_tool_overlap(workspace_dir: str, qualified_names: list[str]) -> None:
    """Persists what THIS query's own init message just revealed (see
    compute_foreign_tool_overlap) so the NEXT query build -- including the
    first one of a fresh process, before any init message of its own has
    arrived -- can already disallow them, instead of only catching up one
    query late every single time. Always overwrites with the current
    finding (even an empty list, once a previously-foreign server goes
    away) -- never accumulates stale entries a past init once saw but the
    current one doesn't. Never raises."""
    try:
        path = _foreign_tool_overlap_path(workspace_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(qualified_names, indent=2) + "\n", encoding="utf-8")
    except Exception as exc:
        log_event("engine", "save_discovered_foreign_tool_overlap_failed", error=str(exc))


def load_discovered_foreign_tool_overlap(workspace_dir: str) -> list[str]:
    path = _foreign_tool_overlap_path(workspace_dir)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:
        log_event("engine", "load_discovered_foreign_tool_overlap_failed", error=str(exc))
        return []
