"""Who does the tasks (the owner, 2027-01-01: «Если вкладка решает несколько задач, каждая из них должна идти своим
исполнителем. А в чат с пользователем попадать только отчеты и нарратор»).

A task (app/task_cards.py) is done by the Akinakes agent whose line of work it is, or, when there is none, by an executor
made for this task alone: an invisible session (app/pseudo_tab.py, activity id = the card's id) in the task's mode, which
goes when the task is closed. What is here:
- the executors: started, resumed from their session or from the card, cut off, put back to the queue;
- the end of a turn of anyone who does a task (settle), the same for an agent's round;
- the way back: one note at a time to the dialogue of the task's tab -- a result to check, a question for the owner, a task
  that cannot go on. The dialogue alone speaks to the owner;
- a limit that ended and an account that changed (app/limit_pauses.py).

The loop of app/akinakes_agents.py calls tick(); what just happened asks for a pass at once with kick()."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from typing import Any, Callable

from app import limit_pauses, pseudo_tab, task_cards, task_model
from app import workspace_dir as _ws
from app.logging_setup import log_event

# A failed turn is taken up again after the interval every retry here always had.
RETRY_AFTER_S = limit_pauses.PROBE_EVERY_S
# Turns that ended with nothing handed in and no step written, before what the executor said last is taken as its result.
SILENT_ENDS_MAX = 2
# How often the dialogue is given the same result when its turn ended without a decision; then it stays in its digest.
ACCEPTANCE_NOTES_MAX = 3
STOPPED_BY_OWNER = "stopped by the user"
AGENT_SUSPENDED = "its agent is suspended"
# A result sent back this many times: the executor plainly fails, and the task's one raise to the strongest model is used.
RETURNS_BEFORE_RAISE = 2

_get_target: Callable[[str], Any] | None = None
_list_tabs: Callable[[], list[str]] | None = None
_live: dict[str, float] = {}            # card id -> monotonic start of the executor this process runs
_lost: dict[str, int] = {}
_last_text: dict[str, str] = {}
_said_at: dict[str, float] = {}         # card id -> when words went into its running turn
_seen_at: dict[str, float] = {}         # card id -> when its turn last said or called anything
_reminded: set[str] = set()             # told once in this start that background work of its own still runs
_noted: dict[str, int] = {}             # card id + state + returns -> notes given to the dialogue in this process
_lock: asyncio.Lock | None = None
_kicked = False
_slot_used = False                      # this step already let one waiting piece of work go on after a limit


def install(get_target: Callable[[str], Any], list_tabs: Callable[[], list[str]] | None) -> None:
    global _get_target, _list_tabs, _lock
    _get_target, _list_tabs, _lock = get_target, list_tabs, None
    limit_pauses.activate()


def ready() -> bool:
    """Executors can be started in this process (the loop runs)."""
    return _get_target is not None


def reset_for_tests() -> None:
    global _get_target, _list_tabs, _lock, _kicked, _slot_used
    _get_target = _list_tabs = _lock = None
    _kicked = _slot_used = False
    for d in (_live, _lost, _last_text, _said_at, _seen_at, _noted):
        d.clear()
    _reminded.clear()


def _target(tab_id: str) -> Any:
    session = _get_target(tab_id) if _get_target is not None else None
    return session if session is not None and not getattr(session, "ended", False) else None


def _iso_in(seconds: float) -> str:
    return (datetime.now().astimezone() + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def retry_time() -> str:
    return _iso_in(RETRY_AFTER_S)


def _resting(card: dict[str, Any]) -> bool:
    return bool(card.get("retryAfter")) and card["retryAfter"] > task_cards.now_iso()


# ---------------------------------------------------------------- the status of its tab

def show(card: dict[str, Any]) -> None:
    """The task is being worked on: the lamp, the status line and the narrator of its tab know it (app/agent_registry.py)."""
    from app import agent_registry

    agent_registry.register(str(_ws.WORKSPACE_DIR), card["tab"], card["id"], card["title"], "task", None)
    _refresh_status(card["tab"])


def hide(card: dict[str, Any]) -> None:
    from app import agent_registry

    if agent_registry.finish(str(_ws.WORKSPACE_DIR), card["tab"], card["id"], card.get("state")):
        _refresh_status(card["tab"])


def _refresh_status(tab_id: str) -> None:
    session = _target(tab_id)
    if session is not None:
        try:
            session._publish_status_if_changed()
        except Exception as exc:  # noqa: BLE001 -- the next watchdog tick says it
            log_event("engine", "task_status_failed", tab_id=tab_id, error=str(exc)[:200])


def observe(card_id: str, kind: str, text: str) -> None:
    """What an executor says and which tools it calls, as it happens."""
    _seen_at[card_id] = time.monotonic()
    if kind == "text":
        _last_text[card_id] = text
    card = task_cards.load(card_id)
    if card is None:
        return
    from app import agent_registry

    agent_registry.progress(str(_ws.WORKSPACE_DIR), card["tab"], card_id, text if kind == "text" else card.get("next") or None,
                            text if kind == "tool" else None)


# ---------------------------------------------------------------- hooks of app/pseudo_tab.py

def engine_of(card_id: str) -> str | None:
    card = task_cards.load(card_id)
    return card["mode"] if card else None


def blocked(card_id: str) -> bool:
    card = task_cards.load(card_id)
    return card is None or card["state"] not in task_cards.OPEN_STATES


def keep(activity_id: str, session: Any) -> bool:
    """True: the turn ended, but the session is not to go yet: words reached it that no turn has read, or work it started in
    the background still runs and comes back to this session."""
    if not task_cards.is_task_activity(activity_id):
        return False
    card = task_cards.load(activity_id)
    if card is None or card["state"] != task_cards.WORKING:
        return False
    if getattr(session, "queue", None) or getattr(session, "turn_pending", False):
        return True
    from app import agent_registry
    from app.operations import REGISTRY

    tab = pseudo_tab.pseudo_tab_id(card["tab"], activity_id)
    names = [op.tool_name for op in REGISTRY.running_for_tab(tab)]
    names += [e.get("description") or i for i, e in agent_registry.running(str(_ws.WORKSPACE_DIR), tab).items()]
    if not names:
        return False
    if activity_id not in _reminded:
        _reminded.add(activity_id)
        session.inject_own_note(
            f"[Internal: your turn ended while work you started in the background still runs: {'; '.join(names)[:600]}. If the task "
            "waits for it, reply exactly [[NO_UPDATE]]: it comes back to you here when it ends. If the task is finished without it, "
            "hand the result in now with task_result.]", suppress_narration=True)
    log_event("engine", "task_kept_for_background_work", task=activity_id, running=len(names))
    return True


def turn_begins(card_id: str) -> None:
    for d in (_last_text, _said_at, _seen_at):
        d.pop(card_id, None)
    _reminded.discard(card_id)


def turn_ended(card_id: str) -> str:
    """What was said last in it."""
    return _last_text.pop(card_id, "")


def on_result(card_id: str, message: dict[str, Any]) -> None:
    """A turn of an executor ended and its session is gone."""
    _live.pop(card_id, None)
    card = task_cards.load(card_id)
    if card is None:
        return
    hide(card)
    settle(card, message, turn_ended(card_id))
    kick()


def settle(card: dict[str, Any], message: dict[str, Any], text: str) -> dict[str, Any] | None:
    """What a task is after a turn on it ended. A state its executor set itself (a question, a result) stands."""
    card_id = card["id"]
    if card["state"] != task_cards.WORKING:
        return card
    if message.get("is_error"):
        if limit_pauses.held(card["mode"]):
            return task_cards.set_state(card_id, task_cards.WAITING_LIMIT)
        errors = int(card.get("errors") or 0) + 1
        return task_cards.set_state(card_id, task_cards.QUEUED, f"a turn failed ({message.get('subtype') or 'error'}), taken up again",
                                    retryAfter=_iso_in(RETRY_AFTER_S), errors=errors)
    if _said_at.get(card_id, 0.0) > _seen_at.get(card_id, 0.0):
        task_cards.change(card_id, lambda c: c["words"][-1].update(given=False))     # said into a turn that was already ending
        card = task_cards.load(card_id) or card
    if task_cards.ungiven(card):
        return task_cards.set_state(card_id, task_cards.QUEUED, errors=0)
    silent = int(card.get("silentEnds") or 0) + 1
    if silent < SILENT_ENDS_MAX:
        return task_cards.set_state(card_id, task_cards.QUEUED, silentEnds=silent, errors=0)
    return hand_in(card_id, text or "(it stopped without a word of what came out)")


def hand_in(card_id: str, text: str, files: list[str] | None = None) -> dict[str, Any] | None:
    """The executor's result goes to the dialogue, which checks it. An agent's own line of work has nobody waiting for it."""
    if files:
        task_cards.note_step(card_id, files=files)
    if (task_cards.load(card_id) or {}).get("kind") != task_cards.TASK:
        return task_cards.set_state(card_id, task_cards.DONE, result={"at": task_cards.now_iso(), "text": text.strip()}, next="")
    return task_cards.set_state(card_id, task_cards.ACCEPTANCE, result={"at": task_cards.now_iso(), "text": text.strip()},
                                silentEnds=0, errors=0, told=None, next="")


# ---------------------------------------------------------------- what an executor is told

def _rules(card: dict[str, Any]) -> str:
    return (
        "HOW YOU WORK\n"
        "- You are Caroline at work on this one task, in a session of its own. You do not talk with the user here: another part "
        "of you does. Nothing you write here is shown to them. Do the whole task yourself, to the end.\n" + _HANDLING
        + f"- Everything about this task and nothing else. Its number is {card['id']}; the user does not know such numbers."
    )


def agent_rules(card: dict[str, Any]) -> str:
    """The same for an Akinakes agent, whose round this task has to itself (app/akinakes_agents.py)."""
    whose = ("a task of the user's" if card["kind"] == task_cards.TASK else "a line of work you opened yourself")
    return (
        f"THIS ROUND IS ONE TASK ({whose}); it has this session to itself until it is closed. For it, these rules stand over the ones above:\n"
        + _HANDLING + "- Not agent_ask_owner and not agent_report_submit for this task: task_ask and task_result are its way to the user.\n"
        "- A letter, a message or a post in the user's own name is not yours to send: hand the final text in with task_result, saying to whom and from where; it is sent from the conversation after their yes.\n"
        f"- Its number is {card['id']}."
    )


_HANDLING = (
    "- After each step that is worth keeping, call task_step: what is done, what comes next, which files hold the work. If this "
    "session breaks off, the work is taken up from there, so write it BEFORE and AFTER anything that cannot be undone or "
    "repeated (a form sent, a post published, a payment).\n"
    "- What only the user can settle (a decision, a yes to a draft, a code, a file) goes to them with task_ask, one question "
    "at a time, with the whole draft word for word when it is about a text. First do all that does not depend on it. After "
    "task_ask end your turn: the answer brings you back here.\n"
    "- When it is finished, check it yourself against what was asked (open the files, look at the pictures), then hand it in "
    "with task_result: what came out, where it is, what the user should know, and honestly what is not done. Then end your turn.\n"
    "- Later words of the user stand over earlier ones. Do nothing they did not ask for. Other tasks are not yours.\n"
)


def start_prompt(card: dict[str, Any]) -> str:
    head = "[A task of the user's is given to you.]" if not card.get("done") and not card.get("starts") else (
        "[A task of the user's is given to you; part of it is already done in an earlier session, which is gone. Go on from where the "
        "card says it stands. Look at what is really there (files, sent messages) before you repeat anything.]")
    return f"{head}\n\n{task_cards.full_text(card)}\n\n{_rules(card)}"


def resume_prompt(card: dict[str, Any], words: list[dict[str, Any]]) -> str:
    parts = [f"[The task {card['id']} \"{card['title']}\" goes on in this session from where you were.]"]
    if words:
        parts.append("THE USER'S NEW WORDS on it, in order (they stand over what was said before):\n" + task_cards.words_text(words))
    if card.get("returnedNow"):
        parts.append(f"YOUR RESULT WAS CHECKED AND SENT BACK. What is wrong with it:\n{card['returnedNow']}")
    if card.get("next"):
        parts.append(f"The next step you had written: {card['next']}")
    if card.get("actions"):
        parts.append(f"Sent, published or paid in this task (never repeat one that went through or whose outcome is not known):\n{task_cards.actions_text(card)}")
    if card.get("silentEnds") and not words:
        parts.append("Your last turn ended without task_result, task_ask or task_step. If the work is finished, hand it in with task_result; "
                     "if not, go on with it now.")
    parts.append("Finish with task_result, or ask with task_ask. The whole card, if something of it has slipped from you: task_show.")
    return "\n\n".join(parts)


def words_prompt(text: str) -> str:
    return (f"[The user has just said on this task; it stands over what was said before]\n{text}\n"
            "[Take it into account from this point of the work; do not answer it in words.]")


# ---------------------------------------------------------------- starting them

def gate(mode: str, waited: bool, look: bool = False) -> bool:
    """Whether work of this mode may start now. During a pause one piece of work asks, when it is time to; after one, those who
    waited go on one per step, in the order they are asked for here. look: only to see, nothing is taken."""
    global _slot_used
    asks = bool(limit_pauses.held(mode))
    if asks and (not limit_pauses.probe_due(mode) or _slot_used or limit_pauses.waits(mode)):
        return False
    if not asks and not waited:
        return True
    if _slot_used:
        return False
    if not look:
        _slot_used = True
        if asks:
            limit_pauses.probe_started(mode)
    return True


def other_account(card: dict[str, Any]) -> bool:
    now = limit_pauses.account_of(card["mode"])
    return bool(now and card.get("account") and card["account"] != now)


def runnable(card: dict[str, Any]) -> bool:
    if card["state"] not in (task_cards.QUEUED, task_cards.WAITING_LIMIT) or _resting(card):
        return False
    before = task_cards.load(card.get("after") or "")
    return before is None or before["state"] not in task_cards.OPEN_STATES


def session_of(card: dict[str, Any]) -> str | None:
    """The session this task was last worked on in, whoever works on it."""
    from app import akinakes_agents
    from app.durability import load_tab_session_id

    kept, mode, rec = (card.get("sessions") or {}).get(card["mode"]), card["mode"], None
    if card.get("agent"):
        rec = akinakes_agents.load(card["agent"])
        if rec is None or rec.get("task") != card["id"]:      # between its rounds the card itself keeps it
            return kept
    tab = pseudo_tab.pseudo_tab_id(rec["tabId"] if rec else card["tab"], card.get("agent") or card["id"])
    return load_tab_session_id(str(_ws.WORKSPACE_DIR), tab, engine=mode) or (kept if rec else None)


def carry_session(card: dict[str, Any], tab_id: str) -> dict[str, Any]:
    """The task goes to a worker of its own in this tab, or to another tab: it goes on in the very same session. What the card
    says of its sessions then."""
    from app.durability import save_tab_session_id

    session_id = session_of(card)
    if not session_id:
        return {"sessions": {}}
    save_tab_session_id(str(_ws.WORKSPACE_DIR), pseudo_tab.pseudo_tab_id(tab_id, card["id"]), session_id, engine=card["mode"])
    return {"sessions": {card["mode"]: "own"}}


async def earlier_session(card: dict[str, Any]) -> str:
    """Another engine cannot open the session the task was worked on in before: the new one is told where its whole record is,
    the way a reset session is (app/archive_chunks.py splits a long one). "" when there was none."""
    if not card.get("earlierSession"):
        return ""
    from app.archive_chunks import chunk_archive
    from app.durability import dehydrated_dir, session_transcript_path

    folder, session_id = str(_ws.WORKSPACE_DIR), card["earlierSession"]

    def record() -> str | None:
        path = session_transcript_path(folder, session_id)
        if not path.exists():
            return None
        return str(chunk_archive(path, dehydrated_dir(folder) / f"{session_id}-chunks") or path)

    try:
        where = await asyncio.to_thread(record)
    except Exception as exc:  # noqa: BLE001 -- the card alone is given then
        log_event("engine", "task_earlier_session_unreadable", task=card["id"], error=str(exc)[:300])
        return ""
    return (f"\n\nThe whole record of the earlier session of this task is at {where}. Read it before you go on: everything found, tried and done "
            "there is yours to build on.") if where else ""


async def _start(card: dict[str, Any]) -> bool:
    from app import memory_turns
    from app.durability import clear_tab_session_id, load_tab_session_id

    card_id, mode = card["id"], card["mode"]
    tab = pseudo_tab.pseudo_tab_id(card["tab"], card_id)
    fresh = not (card.get("sessions") or {}).get(mode) or not load_tab_session_id(str(_ws.WORKSPACE_DIR), tab, engine=mode)
    words = task_cards.ungiven(card)
    prompt = start_prompt(card) + await earlier_session(card) if fresh else resume_prompt(card, words)
    if fresh:
        clear_tab_session_id(str(_ws.WORKSPACE_DIR), tab, engine=None)
    from app.task_router import choose_level

    await choose_level(card)
    if not runnable(task_cards.load(card_id) or {"state": task_cards.CANCELLED}):
        return False            # cancelled or stopped meanwhile
    _live[card_id] = time.monotonic()
    card = task_cards.set_state(card_id, task_cards.WORKING, account=limit_pauses.account_of(mode) or card.get("account"),
                                starts=int(card.get("starts") or 0) + 1, retryAfter=None, question=None, returnedNow=None,
                                sessions={mode: "own"}, told=None)
    try:
        session = await pseudo_tab.get_or_create_pseudo_session(card["tab"], card_id, _get_target)
        if (task_cards.load(card_id) or {}).get("state") != task_cards.WORKING:
            pseudo_tab.kill_activity(card_id)           # cancelled or stopped while it was starting
            _live.pop(card_id, None)
            return False
        memory_turns.start_service_turn(tab)
        pseudo_tab.set_pseudo_turn_task(tab, card["title"])
        turn_begins(card_id)
        ok = bool(session.inject_proactive(prompt, task_cards.attachments_of(card) if fresh else [], suppress_narration=True))
    except Exception as exc:  # noqa: BLE001 -- the card stays; it is tried again
        log_event("engine", "task_start_failed", task=card_id, error=str(exc)[:300], error_type=type(exc).__name__)
        ok = False
    if not ok:
        _live.pop(card_id, None)
        pseudo_tab.kill_activity(card_id)
        task_cards.set_state(card_id, task_cards.QUEUED, retryAfter=_iso_in(RETRY_AFTER_S), sessions={} if fresh else card["sessions"])
        return False
    task_cards.mark_given(card_id, words)
    show(card)
    log_event("engine", "task_started", tab_id=card["tab"], task=card_id, mode=mode, fresh=fresh, starts=card["starts"], words=len(words))
    return True


async def _start_due() -> None:
    from app import topup_gate

    funds: bool | None = None
    for card in task_cards.all_open():
        if card.get("agent") or card["kind"] != task_cards.TASK:
            continue
        card_id = card["id"]
        if card["state"] == task_cards.WORKING and card_id not in _live:
            log_event("engine", "task_executor_gone", tab_id=card["tab"], task=card_id)       # a restart, or a session that vanished
            hide(card)
            card = task_cards.set_state(card_id, task_cards.QUEUED) or card
        if pseudo_tab.has_activity_session(card_id) or not runnable(card):
            continue
        waited = card["state"] == task_cards.WAITING_LIMIT
        if funds is None:
            funds = await topup_gate.has_funds()
        why = "" if funds else "the piastre balance is used up"
        if why or not gate(card["mode"], waited):
            why = why or limit_pauses.held(card["mode"])
            if why and (not waited or card.get("stateWhy") != why):
                task_cards.set_state(card_id, task_cards.WAITING_LIMIT, why)
            continue
        await _start(card)


def _watch_lost() -> None:
    """An executor whose session is gone without an end is counted lost at the second look, and its task goes on."""
    for card_id in list(_live):
        if pseudo_tab.has_activity_session(card_id):
            _lost.pop(card_id, None)
            continue
        _lost[card_id] = _lost.get(card_id, 0) + 1
        if _lost[card_id] >= 2:
            _live.pop(card_id, None)
            _lost.pop(card_id, None)


def _sweep_status() -> None:
    """Entries of tasks nobody works on any more (a restart) leave the lamp of their tab."""
    from app import agent_registry, akinakes_agents

    for tab in _tabs():
        for task_id, entry in list(agent_registry.running(str(_ws.WORKSPACE_DIR), tab).items()):
            if entry.get("task_type") == "task" and task_id not in _live and not akinakes_agents.works_on(task_id):
                agent_registry.finish(str(_ws.WORKSPACE_DIR), tab, task_id, "gone")
                _refresh_status(tab)


def _tabs() -> list[str]:
    try:
        return [t for t in (_list_tabs() if _list_tabs else []) if t and not pseudo_tab.is_pseudo_tab_id(t)]
    except Exception:  # noqa: BLE001
        return []


def begin_step() -> None:
    """Called by the loop before anything of this step starts: account changes, and the sessions that wait for a limit."""
    global _slot_used
    for mode in limit_pauses.changed_accounts():
        _account_changed(mode)
    _slot_used = limit_pauses.move_waits()


async def tick() -> None:
    """One step of the loop, after the agents' own."""
    await _pass(watch=True)


async def _pass(watch: bool = False) -> None:
    global _lock
    if not ready():
        return
    from app import akinakes_agents

    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if watch:
            _watch_lost()
            _sweep_status()
        if not akinakes_agents.stopped():
            await _start_due()
        give_notes()


def kick() -> None:
    """A pass right now, not at the next step of the loop: a task was given, answered, handed in."""
    global _kicked
    if _kicked or not ready():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _kicked = True

    async def run() -> None:
        global _kicked
        _kicked = False
        try:
            await _pass()
        except Exception as exc:  # noqa: BLE001 -- the loop's next step does it
            log_event("engine", "task_pass_failed", error=str(exc)[:300], error_type=type(exc).__name__)

    loop.create_task(run())


# ---------------------------------------------------------------- what the dialogue does to a task

def _cut_off(card: dict[str, Any]) -> None:
    """Whoever works on this card now stops, at once. The card says what it is after that, before this is called."""
    if card.get("agent"):
        from app import akinakes_agents

        akinakes_agents.cut_off_task(card["agent"], card["id"])
    else:
        _live.pop(card["id"], None)
        pseudo_tab.kill_activity(card["id"])
    hide(card)


def say(card_id: str, text: str, attachments: list[Any] | None = None) -> str:
    """The owner's words on a task, as he wrote them: into the running turn at once, or into the card for the next one.
    Returns what became of them, for the dialogue."""
    card = task_cards.load(card_id)
    if card is None or card["state"] not in task_cards.OPEN_STATES:
        return "this task is closed; what the user wants now is a new task"
    task_cards.add_attachments(card_id, attachments or [])
    activity = card.get("agent") or card_id
    session = pseudo_tab.activity_session(activity) if card["state"] == task_cards.WORKING else None
    if session is not None and session.inject_proactive(words_prompt(text), attachments or [], suppress_narration=True):
        task_cards.add_words(card_id, text, given=True)
        _said_at[card_id] = time.monotonic()
        log_event("engine", "task_words_into_turn", tab_id=card["tab"], task=card_id)
        return "passed on at once; the work goes on with it"
    task_cards.add_words(card_id, text)
    if card["state"] == task_cards.WAITING_OWNER and agent_suspended(card):
        return (f"kept, but its agent is suspended: if they want it switched on, agent_resume ({card['agent']}); if the task is to be done without it, "
                f"task_move (task={card_id}, to=worker)")
    if card["state"] in (task_cards.WAITING_OWNER, task_cards.ACCEPTANCE):
        task_cards.set_state(card_id, task_cards.QUEUED, silentEnds=0, retryAfter=None)
    kick()
    return "the work goes on with it" if card["state"] != task_cards.WAITING_LIMIT else "kept; the work goes on with it when the AI limit is back"


def agent_suspended(card: dict[str, Any]) -> bool:
    from app import akinakes_agents

    rec = akinakes_agents.load(card.get("agent") or "") if card.get("agent") else None
    return rec is not None and rec.get("state") == "suspended"


def cancel(card_id: str, why: str = "") -> bool:
    card = task_cards.load(card_id)
    if card is None or card["state"] not in task_cards.OPEN_STATES:
        return False
    task_cards.set_state(card_id, task_cards.CANCELLED, why or "the user no longer wants it")
    _cut_off(card)
    kick()
    return True


def accept(card_id: str) -> bool:
    card = task_cards.load(card_id)
    if card is None or card["state"] not in task_cards.OPEN_STATES:
        return False
    task_cards.set_state(card_id, task_cards.DONE)
    _cut_off(card)
    kick()
    return True


def send_back(card_id: str, what: str) -> str:
    """The dialogue found the result wrong: the same executor goes on with the same session."""
    card = task_cards.load(card_id)
    if card is None or card["state"] != task_cards.ACCEPTANCE:
        return "there is no result of this task to send back"
    at = task_cards.now_iso()
    card = task_cards.change(card_id, lambda c: c["returns"].append({"at": at, "text": what.strip()})) or card
    if len(card["returns"]) >= RETURNS_BEFORE_RAISE and not card.get("raised"):
        task_cards.change(card_id, level="strongest", model=None, raised={"at": at, "why": "its result was sent back twice"})
    task_cards.set_state(card_id, task_cards.QUEUED, returnedNow=what.strip(), silentEnds=0)
    kick()
    return "sent back; the work goes on"


def move(card_id: str, mode: str) -> str:
    """To another mode, or from its agent to a worker of its own (the owner's word only). Without its agent it goes on in the
    same session; another engine cannot open it and is given its record (earlier_session)."""
    card = task_cards.load(card_id)
    if card is None or card["state"] not in task_cards.OPEN_STATES:
        return "this task is closed"
    if mode == "worker":
        if not card.get("agent"):
            return "no agent has this task"
        was = card["state"]
        carried = carry_session(card, card["tab"])
        open_question = was == task_cards.WAITING_OWNER and bool(card.get("question"))
        task_cards.set_state(card_id, was if open_question or was == task_cards.ACCEPTANCE else task_cards.QUEUED, retryAfter=None)
        if was == task_cards.WORKING:
            _cut_off(card)
        task_cards.change(card_id, agent=None, **carried)
        kick()
        return "it goes on without the agent, from the last step written"
    if mode not in task_cards.MODES:
        return f"it goes to one of {', '.join(task_cards.MODES)}, or to worker (without its agent)"
    if card.get("agent"):
        return "an agent works in its own mode: change the agent's mode (agent_update), or give the task to somebody else"
    if card["mode"] == mode:
        return f"it already runs on {mode}"
    was = card["state"]
    state = task_cards.QUEUED if was in (task_cards.WORKING, task_cards.WAITING_LIMIT) else was
    task_cards.set_state(card_id, state, mode=mode, earlierSession=session_of(card) or card.get("earlierSession"), sessions={}, account=None,
                         retryAfter=None)
    if was == task_cards.WORKING:
        _cut_off(card)
    kick()
    return f"it goes on on {mode}, from the last step written"


def make_urgent(card_id: str) -> bool:
    card = task_cards.change(card_id, urgent=True)
    kick()
    return card is not None


def stop_of_tab(tab_id: str) -> int:
    """The owner's Stop on a tab: every task given from it stops now and goes on only on his word (he says "go on")."""
    stopped = 0
    for card in task_cards.open_of_tab(tab_id):
        if card["state"] not in (task_cards.QUEUED, task_cards.WORKING, task_cards.WAITING_LIMIT):
            continue
        task_cards.set_state(card["id"], task_cards.WAITING_OWNER, STOPPED_BY_OWNER)
        if card["state"] == task_cards.WORKING:
            _cut_off(card)
        stopped += 1
    return stopped


def stop_everything() -> int:
    """Everything stops: the executors are cut off and their tasks wait in the queue, which the loop does not touch until
    the owner's word."""
    stopped = 0
    for card in task_cards.all_open():
        if card["state"] == task_cards.WORKING:
            task_cards.set_state(card["id"], task_cards.QUEUED)
            if not card.get("agent"):
                _cut_off(card)
                stopped += 1
            else:
                hide(card)
    return stopped


# ---------------------------------------------------------------- what an executor does to its task

def at_step(card_id: str) -> str:
    """After a step was written: "" to go on, or why the work is to stop here for now (it is then cut off and waits in the
    queue): another account came, and a process that reads the new sign-in goes on with this very session; or its agent has an urgent one."""
    card = task_cards.load(card_id)
    if card is None or card["state"] != task_cards.WORKING:
        return ""
    if other_account(card):
        task_cards.set_state(card_id, task_cards.QUEUED)
        why = "the work goes on in this session in a moment"
    elif card.get("agent") and not card.get("urgent") and any(c.get("urgent") and runnable(c) for c in task_cards.open_of_agent(card["agent"])):
        task_cards.set_state(card_id, task_cards.QUEUED, "an urgent task goes first")
        why = "an urgent task of the user's goes first; this work goes on after it"
    else:
        return ""
    _later(lambda: (_cut_off(card), kick()))
    return why


def ask(card_id: str, question: str) -> dict[str, Any] | None:
    return task_cards.set_state(card_id, task_cards.WAITING_OWNER, question={"at": task_cards.now_iso(), "text": question.strip()},
                                silentEnds=0, errors=0, told=None)


def _later(fn: Callable[[], Any]) -> None:
    """After the call that is under way has returned to its session."""
    try:
        asyncio.get_running_loop().call_soon(fn)
    except RuntimeError:
        fn()


# ---------------------------------------------------------------- limits and accounts

def on_limit(tab_id: str) -> None:
    """A task's session met the limit: the card waits, not the session (app/chat_session_mixins/retry_reconnect.py)."""
    card = task_model.card_of_tab(tab_id)
    if card is None:
        return
    if card["state"] == task_cards.WORKING:
        task_cards.set_state(card["id"], task_cards.WAITING_LIMIT)
    _later(lambda: _cut_off(card))


def _account_changed(mode: str) -> None:
    """Another account of this mode: the tasks that waited go on there in their own sessions, those that run go over at
    their next written step (at_step), the dialogues get a process that reads the new sign-in."""
    for tab in _tabs():
        session = _target(tab)
        if session is None or limit_pauses.mode_of(session) != mode or not getattr(session, "client", None):
            continue
        if session.turn_pending:
            session.fresh_process_after_turn = True
        else:
            session.force_restart()


# ---------------------------------------------------------------- notes to the dialogue

def _note_text(card: dict[str, Any]) -> str:
    state = card["state"]
    if state == task_cards.ACCEPTANCE:
        return (
            f"{task_model.NOTE_HEADER} A task is handed in for your check.\n\n{task_cards.full_text(card)}\n\n"
            "Check it yourself against what the user asked, before they hear of it: open the files and look at the pictures it names, "
            "compare with the original if there is one, see that what was to be sent or published is really there. The report is a claim, not proof.\n"
            f"- It is right: task_accept (task={card['id']}), then tell the user in your own words what came out and where it is.\n"
            f"- It is not: task_return (task={card['id']}) with exactly what is wrong; then reply exactly [[NO_UPDATE]]: the user need not hear of it.\n"
            "- It leaves a letter, a message or a post in the user's name for you to send: show them the final text word for word, send it yourself "
            "after their yes, and accept the task when it has gone.\n"
            "- It is as good as it can be made and something of what was asked is missing: accept it and say plainly what is missing.\n" + _VOICE)
    return (
            f"{task_model.NOTE_HEADER} The work on \"{card['title']}\" ({card['id']}) needs something of the user:\n\n{card['question']['text']}\n\n"
            "Put it to them now, this one question and nothing else, in your own words; a draft is shown word for word, whole. If the "
            f"conversation or your memory already holds the answer, do not ask: pass it on with task_message (task={card['id']}) and reply "
            "exactly [[NO_UPDATE]]. Their answer goes back to the work by itself.\n" + _VOICE)


_VOICE = ("You speak for yourself: it is your own work, done by you. Name the matter at the start, so that they know at once which of their "
          "requests it is. Never mention workers, agents that took it, cards, numbers of tasks or this note.")


def _note_key(card: dict[str, Any]) -> str:
    """Each result handed in is a matter of its own: a task sent back is told again when it returns."""
    return f"{card['id']}:{card['state']}:{len(card['returns'])}"


def _needs_note(card: dict[str, Any]) -> bool:
    if card["state"] == task_cards.ACCEPTANCE:
        return _noted.get(_note_key(card), 0) < ACCEPTANCE_NOTES_MAX
    return card["state"] == task_cards.WAITING_OWNER and bool(card.get("question")) and not card.get("told")


def _free(session: Any) -> bool:
    """The dialogue is between turns and nobody is being heard: a note can be given now."""
    return not (session.turn_pending or getattr(session, "queue", None) or getattr(session, "_held_user_messages", None)
                or getattr(session, "_owner_stop_latched", False) or getattr(session, "forced_compaction_result_pending", False)
                or (session.conn_state or {}).get("kind") != "connected")


def tab_closed(tab_id: str, home: str = "1") -> int:
    """A tab was closed for good, and its number may be given to another: what it had under way goes on as the first tab's."""
    moved = 0
    for card in task_cards.all_open():
        if card["tab"] != tab_id or tab_id == home:
            continue
        running = card["state"] == task_cards.WORKING and not card.get("agent")
        hide(card)
        if running:
            task_cards.set_state(card["id"], task_cards.QUEUED)
            _cut_off(card)
        task_cards.change(card["id"], tab=home, **({} if card.get("agent") else carry_session(card, home)))
        moved += 1
    task_model.DialogueHold(tab_id).forget()
    if moved:
        kick()
    return moved


def give_notes() -> None:
    """At most one note per dialogue, only when it is free. One question at a time: while one stands, the next waits."""
    busy: set[str] = set()
    cards = [c for c in task_cards.all_open() if c["kind"] == task_cards.TASK]
    asked = {c["tab"] for c in cards if c["state"] == task_cards.WAITING_OWNER and c.get("question") and c.get("told")}
    for card in cards:
        if not _needs_note(card):
            continue
        session = _target(card["tab"])
        tab = card["tab"]
        if session is None or tab in busy or not _free(session) or limit_pauses.held(limit_pauses.mode_of(session)):
            continue
        if card["state"] == task_cards.WAITING_OWNER and tab in asked:
            continue
        busy.add(tab)
        if session.inject_own_note(_note_text(card), suppress_narration=False):     # the owner's own task: the narrator speaks
            key = _note_key(card)
            _noted[key] = _noted.get(key, 0) + 1
            task_cards.change(card["id"], told=task_cards.now_iso())
            log_event("engine", "task_note_given", tab_id=tab, task=card["id"], state=card["state"], times=_noted[key])
