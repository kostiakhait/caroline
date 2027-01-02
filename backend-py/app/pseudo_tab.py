"""Per-background-activity invisible "pseudo-tab" sessions.

Per explicit instruction (2026-10-15, reshaped 2026-10-19 after a confirmed
live incident -- see below): "для каждой вкладки отдельную невидимую
'псевдовкладку' для фоновых процессов с собственной опорной моделью...
Основная модель вообще не должна заниматься фоновыми задачами, только знать
об их существовании." Every background CHORE (a fired reminder, see
main.py's _on_reminder_due; a sub-agent's own asynchronous completion
report, see chat_session_mixins/watchdog.py's _track_background_tasks) gets
its OWN freshly-created, invisible, headless ChatSession, used for exactly
one turn and then disposed -- never the real tab's own live session, and
never shared with any OTHER background chore either.

Reshaped (2026-10-19) from "one shared `{tab}-bg` session per real tab,
reused forever across every chore" to "one `{tab}-bg-{activity}` session per
CHORE INSTANCE, created on demand and disposed once its one turn's result
relays out" -- per explicit instruction ("каждая фоновая активность должна
быть ОТДЕЛЬНОЙ ниткой рассуждений... никогда не должны поступать одной и
той же модели"), after a live incident where a real tab's own model called
the Claude Agent SDK's own NATIVE ScheduleWakeup tool (see
chat_session_shared.py's own note on the SDK's native `/loop` mechanism,
which bypasses this whole module entirely) to self-reschedule an ongoing
background check directly in its own live session, repeatedly re-waking
that same session and at one point causing it to misread which message was
"the previous message" when the real user asked it to look back and
answer. ScheduleWakeup and friends are now blocked outright (see
chat_session_mixins/engine_lifecycle.py's own disallowed_tools) -- this
module's own job is the other half: make sure that even a LEGITIMATE
background chore (a reminder, an async sub-agent report) never ends up
sharing one session/one conversation history with a different chore, or
with the real tab's own live dialogue.

Deliberately NOT inserted into main.py's `sessions` dict (same precedent as
get_or_create_ratatosk_session's own RATATOSK_TAB_ID session -- though that
one inconsistently DOES end up in `sessions` too; this module does not
repeat that): a pseudo-tab is not a conversation surface the phone companion
app (_active_tab_ids/_companion_tab_status) or /api/status's "tabs" list
should ever see. Diagnosability instead goes through logs and
agent_registry.py's own per-tab files (agents-<id>.json,
running-agents-<id>.txt), which already work for any arbitrary tab_id
string with zero changes needed there.

Module-level state lives HERE, not in main.py, because both main.py
(reminder routing) and chat_session_mixins/watchdog.py (sub-agent
reactivation) need to read/write it, and chat_session.py cannot import
main.py (main.py already imports ChatSession from chat_session.py -- that
would be circular)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from app.durability import clear_tab_session_id, load_chat_mode, save_chat_mode
from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR

if TYPE_CHECKING:
    from app.chat_session import ChatSession

# Separates the real tab id from the activity id inside a pseudo tab_id
# string (f"{real_tab_id}{_PSEUDO_MARKER}{activity_id}") -- a real tab_id
# never naturally contains this exact substring, so real_tab_id_from_pseudo
# can split on its first occurrence unambiguously.
_PSEUDO_MARKER = "-bg-"


def pseudo_tab_id(real_tab_id: str, activity_id: str) -> str:
    return f"{real_tab_id}{_PSEUDO_MARKER}{activity_id}"


def real_tab_id_from_pseudo(pseudo_id: str) -> str:
    idx = pseudo_id.find(_PSEUDO_MARKER)
    return pseudo_id[:idx] if idx != -1 else pseudo_id


def activity_id_from_pseudo(pseudo_id: str) -> str:
    idx = pseudo_id.find(_PSEUDO_MARKER)
    return pseudo_id[idx + len(_PSEUDO_MARKER):] if idx != -1 else pseudo_id


def _mark_awaiting_retry(pseudo_id: str, waiting: bool) -> None:
    """Mirrors the waiting state into the reminder's own record (a reminder's
    activity_id is its id) so that it survives a restart -- see
    scheduler_plugin.set_reminder_awaiting_retry. Never raises: the chore's
    own reply must not be lost to a failed bookkeeping write."""
    from app.plugins.scheduler_plugin import set_reminder_awaiting_retry  # local: keeps this module's imports light
    try:
        set_reminder_awaiting_retry(activity_id_from_pseudo(pseudo_id), waiting)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "reminder_awaiting_retry_set_failed", pseudo_id=pseudo_id, waiting=waiting, error=str(exc))


def _remember_last_report(pseudo_id: str, text: str) -> None:
    """A reminder's report goes into its own record (scheduler_plugin.set_reminder_last_report),
    for the next firing's fresh session. Never raises, same as _mark_awaiting_retry."""
    from app.plugins.scheduler_plugin import set_reminder_last_report  # local: keeps this module's imports light
    try:
        set_reminder_last_report(activity_id_from_pseudo(pseudo_id), text)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "reminder_last_report_save_failed", pseudo_id=pseudo_id, error=str(exc))


def is_pseudo_tab_id(tab_id: str) -> bool:
    return _PSEUDO_MARKER in tab_id


# The one gate every background activity passes (2026-11-29, the reliable stop of PLAN-CAROLINE-QA part C): a function
# akinakes_agents installs, True for an activity that must not run (a deleted or stopped agent, a cancelled reminder,
# everything while "stop everything" holds). Checked before a session is kept, and on every event of a running one,
# so nothing started a moment before the stop goes on spending.
_activity_blocked: Callable[[str], bool] | None = None


def set_activity_blocked(fn: Callable[[str], bool] | None) -> None:
    global _activity_blocked
    _activity_blocked = fn


# Hooks app/akinakes_agents installs (PLAN-AKINAKES-AGENTS section 3): an agent runs on its own engine, not its tab's; what
# it says and which tools it calls go into its journal (its monologue, shown on its card); its final reply is not relayed
# into the owner's dialogue (an agent talks over the bus, never with the owner); the end of a round settles its record.
_activity_engine: Callable[[str], str | None] | None = None
_activity_observer: Callable[[str, str, str], None] | None = None
_activity_silent: Callable[[str], bool] | None = None
_round_result_hook: Callable[[str, dict[str, Any]], None] | None = None
# True: the turn ended, but the session has more to do by itself and is not disposed (app/task_executors.py keep).
_activity_keep: "Callable[[str, ChatSession], bool] | None" = None
# How many sessions of a pseudo tab have gone: a late event of one that was cut off must not end the one that took its place.
_gone: dict[str, int] = {}


def set_activity_keep(fn: "Callable[[str, ChatSession], bool] | None") -> None:
    global _activity_keep
    _activity_keep = fn


def _kept(activity_id: str, session: "ChatSession | None") -> bool:
    if _activity_keep is None or session is None:
        return False
    try:
        return bool(_activity_keep(activity_id, session))
    except Exception as exc:  # noqa: BLE001 -- the round ends as it always did
        log_event("engine", "activity_keep_failed", activity_id=activity_id, error=str(exc)[:200])
        return False


def set_agent_hooks(*, engine: Callable[[str], str | None] | None = None, observer: Callable[[str, str, str], None] | None = None,
                    silent: Callable[[str], bool] | None = None, round_result: Callable[[str, dict[str, Any]], None] | None = None) -> None:
    global _activity_engine, _activity_observer, _activity_silent, _round_result_hook
    _activity_engine, _activity_observer, _activity_silent, _round_result_hook = engine, observer, silent, round_result


def _observe(activity_id: str, kind: str, text: str) -> None:
    if _activity_observer is None:
        return
    try:
        _activity_observer(activity_id, kind, text)
    except Exception as exc:  # noqa: BLE001 -- the journal must not take the round down
        log_event("engine", "activity_observer_failed", activity_id=activity_id, error=str(exc)[:200])


def _is_silent(activity_id: str) -> bool:
    try:
        return bool(_activity_silent and _activity_silent(activity_id))
    except Exception:  # noqa: BLE001
        return False


def _blocked(activity_id: str) -> bool:
    try:
        return bool(_activity_blocked and _activity_blocked(activity_id))
    except Exception as exc:  # noqa: BLE001 -- a broken gate must not take the chore down with it
        log_event("engine", "activity_gate_failed", activity_id=activity_id, error=str(exc)[:200])
        return False


def _pseudo_ids_of(activity_id: str) -> list[str]:
    return [p for p in {*_pseudo_sessions, *_pseudo_sessions_starting} if activity_id_from_pseudo(p) == activity_id]


def has_activity_session(activity_id: str) -> bool:
    """A session of this activity is alive or starting (any real tab)."""
    return bool(_pseudo_ids_of(activity_id))


def activity_session(activity_id: str) -> "ChatSession | None":
    """The live session of this activity (any real tab), or None while it is starting or after it has gone."""
    for pseudo_id in _pseudo_ids_of(activity_id):
        session = _pseudo_sessions.get(pseudo_id)
        if session is not None and not getattr(session, "ended", False):
            return session
    return None


def live_activity_ids() -> list[str]:
    return sorted({activity_id_from_pseudo(p) for p in {*_pseudo_sessions, *_pseudo_sessions_starting}})


def kill_activity(activity_id: str) -> int:
    """Cuts off everything this activity is doing, now: its running turn, its retry after a usage cap, what it
    had queued. Returns how many sessions went. The caller decides what the activity's record becomes."""
    gone = 0
    for pseudo_id in _pseudo_ids_of(activity_id):
        session = _pseudo_sessions.get(pseudo_id)
        if session is not None:
            try:
                session.stop()
            except Exception as exc:  # noqa: BLE001 -- the dispose below still ends it
                log_event("engine", "kill_activity_stop_failed", pseudo_id=pseudo_id, error=str(exc)[:200])
        _pseudo_turn_last_visible_text.pop(pseudo_id, None)
        _pseudo_turn_task.pop(pseudo_id, None)
        _pseudo_turn_always_relay.discard(pseudo_id)
        _pseudo_turn_reminder.pop(pseudo_id, None)
        _dispose_pseudo_session(pseudo_id)
        _mark_awaiting_retry(pseudo_id, False)   # cut off on purpose: not run again after a restart
        gone += 1
        log_event("engine", "activity_killed", pseudo_id=pseudo_id)
    return gone


def sync_pseudo_tab_engine(workspace_dir: str, real_tab_id: str, pseudo_id: str) -> None:
    """Per explicit instruction (2026-10-15): a pseudo-session must always run
    on the SAME engine/chat_mode as its own real tab, never its own separate
    default -- mirrored into the pseudo tab's own chat-mode file right before
    anything runs on it. load_chat_mode is read fresh every turn (not cached
    on ChatSession), so a freshly-created per-activity session always picks
    up whatever the real tab is on at the moment it's created."""
    own = None
    if _activity_engine is not None:
        try:
            own = _activity_engine(activity_id_from_pseudo(pseudo_id))
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "activity_engine_hook_failed", pseudo_id=pseudo_id, error=str(exc)[:200])
    save_chat_mode(workspace_dir, pseudo_id, own or load_chat_mode(workspace_dir, real_tab_id))


# Per pseudo tab_id (one per activity INSTANCE, never shared) -- the task/
# note that one activity's own turn is about (a reminder's own note, or a
# sub-agent's own description), set right before the inject_proactive()
# call that starts that turn, read-and-cleared once the turn's own result
# relays out (see _make_pseudo_session_send below), so
# check_background_relay_worth can judge the eventual result AGAINST what
# was actually asked, not in isolation. Keyed by the full pseudo_id (unique
# per activity instance) rather than real_tab_id -- with one session per
# activity instance, two chores can never collide on this slot even in
# principle, since they're never the same key.
_pseudo_turn_task: dict[str, str | None] = {}


def set_pseudo_turn_task(pseudo_id: str, task: str | None) -> None:
    _pseudo_turn_task[pseudo_id] = task


def pop_pseudo_turn_task(pseudo_id: str) -> str | None:
    return _pseudo_turn_task.pop(pseudo_id, None)


# Pseudo turns whose result always reaches the owner (2026-11-20): a reminder he asked for (or Caroline set for him)
# must never be dropped by the "routine, nothing new" relay filter -- that filter swallowed the 11:30 reminder about the
# 12:00 session with Anita.
_pseudo_turn_always_relay: set[str] = set()


def set_pseudo_turn_always_relay(pseudo_id: str) -> None:
    _pseudo_turn_always_relay.add(pseudo_id)


# The note of her own one-off reminder a pseudo turn runs: its session waits for the check of its work, and its result
# reaches the first tab when its own is closed. The note itself is never shown to the owner (2026-12-27).
_pseudo_turn_reminder: dict[str, str] = {}


def set_pseudo_turn_reminder(pseudo_id: str, note: str) -> None:
    _pseudo_turn_reminder[pseudo_id] = note


_pseudo_sessions: "dict[str, ChatSession]" = {}
_pseudo_sessions_starting: set[str] = set()
# Per pseudo tab_id -- the in-progress pseudo-turn's own latest real visible
# text, overwritten by each new assistant block, popped once the turn's
# result arrives. See _pseudo_turn_task's own comment for why keying by the
# full pseudo_id (not real_tab_id) makes cross-activity collision
# structurally impossible now, not just unlikely.
_pseudo_turn_last_visible_text: "dict[str, str | None]" = {}

GetTargetSession = Callable[[str], "ChatSession | None"]


def _make_pseudo_session_send(real_tab_id: str, pseudo_id: str, get_target_session: GetTargetSession) -> Callable[[dict[str, Any]], Awaitable[None]]:
    """`send` for one background activity's own, single-use pseudo-session --
    there is no chat window to render this conversation in (same shape as
    the old _background_session_send/_ratatosk_session_send). Tracks the
    turn's own latest real visible text as it streams in; once a genuine
    `result` event arrives, disposes this activity's session (its one job is
    done) and relays whatever was last said into the OWNING real tab's own
    visible chat via ChatSession.deliver_relayed_reply, carrying the task
    this pseudo-turn was about. A turn that never said anything visible
    (every reply was [[NO_UPDATE]] -- the normal, expected outcome for most
    routine chores) relays nothing at all, but the session is disposed
    either way: its one turn is already over."""

    mine = _gone.get(pseudo_id, 0)

    async def _send(event: dict[str, Any]) -> None:
        activity_id = activity_id_from_pseudo(pseudo_id)
        if _gone.get(pseudo_id, 0) != mine:
            return          # this session was cut off; what it still says is nobody's
        if _blocked(activity_id):
            # Deleted, stopped, cancelled: whatever this late event says is dropped, and the session goes.
            if pseudo_id in _pseudo_sessions:
                kill_activity(activity_id)
            return
        await _send_event(event)
        message = event.get("message") or {}
        if (_round_result_hook is not None and event.get("type") == "sdk_message" and message.get("type") == "result"
                and pseudo_id not in _pseudo_sessions):
            # The round is over (the session was disposed, not kept for a retry): akinakes_agents settles its record.
            try:
                _round_result_hook(activity_id, message)
            except Exception as exc:  # noqa: BLE001 -- bookkeeping must not lose the chore's reply
                log_event("engine", "agent_round_result_failed", pseudo_id=pseudo_id, error=str(exc)[:200])

    async def _send_event(event: dict[str, Any]) -> None:
        if event.get("type") != "sdk_message":
            return
        message = event.get("message") or {}
        if message.get("type") == "assistant":
            blocks = (message.get("message") or {}).get("content") or []
            text = "\n".join(
                b.get("text", "") for b in blocks
                if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip()
            ).strip()
            if text:
                _pseudo_turn_last_visible_text[pseudo_id] = text
                _observe(activity_id_from_pseudo(pseudo_id), "text", text)
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    _observe(activity_id_from_pseudo(pseudo_id), "tool", str(b.get("name") or ""))
        elif message.get("type") == "result":
            # A turn that ended on the usage cap (or another failure the
            # session retries on its own) is not the chore's end: the session
            # has a flat 90s retry armed, and disposing it here cancelled that
            # retry -- confirmed live 2026-10-23, the 10:00 and 12:00 mailbox
            # checks were both lost this way and never ran after the cap
            # reset. The session stays until a real reply gets through; its
            # last "visible text" was the cap report, not the chore's answer,
            # so nothing is relayed.
            session = _pseudo_sessions.get(pseudo_id)
            if session is not None and _retry_pending(session):
                _pseudo_turn_last_visible_text.pop(pseudo_id, None)
                log_event(
                    "engine", "pseudo_session_kept_for_retry", pseudo_id=pseudo_id,
                    api_retry=session.api_retry_timer is not None,
                    followup=session.one_shot_followup_timer is not None,
                )
                _mark_awaiting_retry(pseudo_id, True)
                return
            if _kept(activity_id_from_pseudo(pseudo_id), session):
                return
            _mark_awaiting_retry(pseudo_id, False)
            if session is not None and getattr(session, "_post_turn_verdict_pending", False) and pseudo_id in _pseudo_turn_reminder:
                # Her own one-off reminder: the work is checked after its result, and an unfinished one is pushed on in this
                # same session (2026-12-27, live: the session ended with its result, the check that was to push her on died
                # with it, and the turn's "reminder" to the owner was all that came). It ends when the check pushes no more.
                log_event("engine", "pseudo_session_kept_for_check", pseudo_id=pseudo_id)
                session.on_post_turn_settled = lambda: asyncio.ensure_future(_finish(bool(event.get("isVoice"))))
                return
            await _finish(bool(event.get("isVoice")))

    async def _finish(is_voice: bool) -> None:
        if _blocked(activity_id_from_pseudo(pseudo_id)):
            return
        text = _pseudo_turn_last_visible_text.pop(pseudo_id, None)
        task = pop_pseudo_turn_task(pseudo_id)
        always_relay = pseudo_id in _pseudo_turn_always_relay
        _pseudo_turn_always_relay.discard(pseudo_id)
        own_reminder = _pseudo_turn_reminder.pop(pseudo_id, None) is not None
        _dispose_pseudo_session(pseudo_id)
        if _is_silent(activity_id_from_pseudo(pseudo_id)):
            return  # an agent's reply stays in its journal (the observer has it); it talks over the bus only
        if not text:
            # Her reminder is hers (2026-12-09): its note is never shown to the owner in her place (2026-12-27, live: «Кэролайн
            # вместо того, чтобы напомнить СЕБЕ и продолжить, зачем-то напоминает мне»). What he is to be told, she tells him.
            return
        _remember_last_report(pseudo_id, text)
        target = get_target_session(real_tab_id)
        if target is None and own_reminder:
            target = get_target_session("1")  # its tab is closed: the first one still tells him
        if target is None:
            log_event("engine", "pseudo_reply_dropped_no_real_tab", real_tab_id=real_tab_id, pseudo_id=pseudo_id, text_len=len(text))
            return
        extra: dict[str, Any] = {"always": True} if always_relay else {}
        asyncio.create_task(target.deliver_relayed_reply(text, task=task, is_voice=is_voice, **extra))

    return _send


def _retry_pending(session: "ChatSession") -> bool:
    """The session has its own retry armed (_schedule_api_retry or
    _schedule_one_shot_followup_check, both flat 90s): its turn is not over."""
    return session.api_retry_timer is not None or session.one_shot_followup_timer is not None


def is_waiting_on_retry(real_tab_id: str, activity_id: str) -> bool:
    """This activity's pseudo-session is alive and waiting on its own retry
    (see the "result" branch of _make_pseudo_session_send). A recurring
    reminder firing again meanwhile must not stack another copy of the same
    chore into it: the waiting turn runs once the cap lifts, and that one
    run stands for every firing missed in between."""
    session = _pseudo_sessions.get(pseudo_tab_id(real_tab_id, activity_id))
    return session is not None and not session.ended and _retry_pending(session)


def note_missed_firing_on_waiting_session(real_tab_id: str, activity_id: str, text: str) -> bool:
    """Bug fix (2026-10-25), confirmed live (tab 1's 2-hourly mail report
    silently skipped 04:00 and 10:00 on 2026-10-25, both inside a usage-cap
    window): is_waiting_on_retry's "that one run stands for every firing
    missed in between" was only true in the narrow sense that ONE report
    eventually comes out -- the waiting turn resumes its OWN, older task
    from its own context and never learns a later firing was also due, so
    nothing tells it to check fresh. Hand the waiting session a one-line
    note about the missed firing, once per waiting stretch (the flag resets
    when the session is disposed with its turn), so the resumed turn
    reports on current state without stacking a copy per missed slot."""
    session = _pseudo_sessions.get(pseudo_tab_id(real_tab_id, activity_id))
    if session is None or session.ended or getattr(session, "_missed_firing_noted", False):
        return False
    session._missed_firing_noted = True
    return bool(session.inject_proactive(text, suppress_narration=True))


def _dispose_pseudo_session(pseudo_id: str) -> None:
    """A per-activity session's own one turn is over -- tear it down now
    rather than leaving it idle forever (today's `inject_proactive` on an
    already-ended session just silently no-ops, see its own `self.ended`
    check, so nothing re-uses a disposed session by accident). The SAME
    activity_id's next occurrence (a recurring reminder's next firing, a
    fresh sub-agent spawn) lazily creates a brand-new session again, same
    as the very first time."""
    session = _pseudo_sessions.pop(pseudo_id, None)
    _gone[pseudo_id] = _gone.get(pseudo_id, 0) + 1
    _pseudo_sessions_starting.discard(pseudo_id)
    if session is not None:
        session.dispose()


async def _start_pseudo_session(real_tab_id: str, pseudo_id: str, get_target_session: GetTargetSession) -> "ChatSession":
    from app.chat_session import ChatSession  # local: avoids a module-load cycle (chat_session.py imports this module)

    session = ChatSession(
        tab_id=pseudo_id, workspace_dir=WORKSPACE_DIR,
        send=_make_pseudo_session_send(real_tab_id, pseudo_id, get_target_session),
        headless=True, approval_bridge_tab_id=real_tab_id,
    )
    await session.start()
    return session


def get_or_create_pseudo_session_sync(real_tab_id: str, activity_id: str, get_target_session: GetTargetSession, fresh: bool = False) -> "ChatSession | None":
    """Lazily creates one background activity's own pseudo-session --
    synchronous and non-blocking, because this caller (main.py's
    _on_reminder_due, scheduler_plugin.start_due_check_loop's own sync
    callback contract) must return immediately. Returns None (caller
    reports "not yet delivered", same as before) while the session is still
    starting up -- the scheduler simply retries on its own next tick
    (~20s), which is fine for a recurring reminder (there will always be a
    next tick) but would silently lose a true one-shot notification with no
    retry loop of its own -- see get_or_create_pseudo_session below for
    that case.

    `activity_id` identifies THIS specific chore instance (a reminder's own
    id, a sub-agent's own task_id, a fixed label like "shutdown-backup") --
    a DIFFERENT activity_id for the same real_tab_id always gets its own,
    completely separate session, never sharing turn-state or conversation
    history with another activity. Disposed automatically once its one
    turn's result relays out (see _dispose_pseudo_session) -- the same
    activity_id's next occurrence creates a fresh session again.

    `fresh` (2026-10-29, per explicit instruction): the new session object
    still RESUMED the conversation saved under its tab id, so a recurring
    reminder's every firing continued one ever-growing conversation -- the
    2-hourly mail report ran on ~740k tokens of context per call after four
    days. With fresh=True the saved conversation is dropped before the
    session is created; a session that already exists (waiting out a usage
    cap) is returned as it is."""
    pseudo_id = pseudo_tab_id(real_tab_id, activity_id)
    if _blocked(activity_id):
        return None
    sync_pseudo_tab_engine(WORKSPACE_DIR, real_tab_id, pseudo_id)
    existing = _pseudo_sessions.get(pseudo_id)
    if existing is not None:
        return existing
    if pseudo_id not in _pseudo_sessions_starting:
        if fresh:
            clear_tab_session_id(WORKSPACE_DIR, pseudo_id, engine=None)
            log_event("engine", "pseudo_session_fresh_start", pseudo_id=pseudo_id)
        _pseudo_sessions_starting.add(pseudo_id)

        async def _create() -> None:
            session = await _start_pseudo_session(real_tab_id, pseudo_id, get_target_session)
            if _blocked(activity_id):  # deleted or stopped while it was starting
                _pseudo_sessions_starting.discard(pseudo_id)
                session.dispose()
                return
            _pseudo_sessions[pseudo_id] = session
            _pseudo_sessions_starting.discard(pseudo_id)

        asyncio.create_task(_create())
    return None


async def get_or_create_pseudo_session(real_tab_id: str, activity_id: str, get_target_session: GetTargetSession) -> "ChatSession":
    """Async counterpart of get_or_create_pseudo_session_sync, for a caller
    that's already inside an async context and can simply await creation
    instead of polling (2026-10-19, watchdog.py's own async sub-agent-
    completion reroute -- unlike the reminder scheduler's sync callback,
    there's no external retry loop behind a one-shot sub-agent notification,
    so returning None while "still starting" would silently lose it with
    nothing to ever retry it). Waits out a concurrent creation already in
    progress for the exact same activity rather than starting a second one
    (defensive -- in practice a given activity_id, e.g. a sub-agent's own
    unique task_id, is never notified twice concurrently)."""
    pseudo_id = pseudo_tab_id(real_tab_id, activity_id)
    sync_pseudo_tab_engine(WORKSPACE_DIR, real_tab_id, pseudo_id)
    existing = _pseudo_sessions.get(pseudo_id)
    if existing is not None:
        return existing
    if pseudo_id in _pseudo_sessions_starting:
        while pseudo_id in _pseudo_sessions_starting:
            await asyncio.sleep(0.05)
        existing = _pseudo_sessions.get(pseudo_id)
        if existing is not None:
            return existing
    _pseudo_sessions_starting.add(pseudo_id)
    try:
        session = await _start_pseudo_session(real_tab_id, pseudo_id, get_target_session)
        _pseudo_sessions[pseudo_id] = session
        return session
    finally:
        _pseudo_sessions_starting.discard(pseudo_id)
