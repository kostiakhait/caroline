"""Task cards: the main record of every task Caroline has taken (the owner, 2027-01-01: «Нам нужно сделать выбор модели не на
ход, а на задачу», «Если вкладка решает несколько задач, каждая из них должна идти своим исполнителем»).

One task = one card = one executor = one session = one model. The card, not the session, is what a task is: a session that
died, a restart, the end of a limit or another account all take the task up again from its card. The executor is an
Akinakes agent (card["agent"]) or a temporary one made for this task alone (app/task_executors.py); both keep the same card.

A card lives in <workspace>/task_cards/<id>/card.json; a finished or cancelled one moves to task_cards/_closed and stays.
Its id is also the activity id of the temporary executor's background session (app/pseudo_tab.py).

States: queued, working, waiting_owner (a question stands, or the owner stopped it), waiting_limit, acceptance (the result is
with the dialogue, which checks it), done, cancelled. "done" is set by the dialogue, never by the executor.

Sends, publications and payments are written into the card before and after the call (begin_action, end_action): one that
went, or whose outcome is not known, is never made again by a session that takes the task up after a failure."""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app import workspace_dir as _ws
from app.logging_setup import log_event

PREFIX = "tk-"
ROOT = "task_cards"
CLOSED = "_closed"

QUEUED, WORKING, WAITING_OWNER, WAITING_LIMIT = "queued", "working", "waiting_owner", "waiting_limit"
ACCEPTANCE, DONE, CANCELLED = "acceptance", "done", "cancelled"
OPEN_STATES = (QUEUED, WORKING, WAITING_OWNER, WAITING_LIMIT, ACCEPTANCE)
STATES = (*OPEN_STATES, DONE, CANCELLED)

# What a card is: a task of the owner; what came to an agent over the bus; a regular duty of an agent (an idle check, an
# event of its calendar); a line of work an agent opened itself. Only the owner's tasks are the dialogue's to accept.
TASK, MESSAGE, DUTY, OWN = "task", "message", "duty", "own"

# How strong a model the task needs. The names of the models are the ladder's of the mode the task runs in, so a task
# moved to another mode keeps its level (rung_of).
LEVELS = ("light", "strong", "strongest")
MODES = ("claude", "sw", "openai")

DONE_STEPS_KEPT = 40
DIGEST_TITLE_CHARS = 120
CLOSED_SHOWN = 5

_lock = threading.RLock()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def is_task_activity(activity_id: str) -> bool:
    return activity_id.startswith(PREFIX)


def _root() -> Path:
    return Path(_ws.WORKSPACE_DIR) / ROOT


def folder(card_id: str) -> Path:
    """The card's own folder (its attachments live there), open or closed."""
    return _root() / CLOSED / card_id if _index().get(card_id, (False, ""))[0] else _root() / card_id


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    if path.name == "card.json":
        _index()[path.parent.name] = (path.parent.parent.name == CLOSED, text)


_known: tuple[str, dict[str, tuple[bool, str]]] | None = None


def _index() -> dict[str, tuple[bool, str]]:
    """Every card of this workspace, id -> (closed, its text): read from the disk once, then kept here. Only this process writes
    cards, and they are asked for at every step, on the event loop, where a read can stand for seconds (app/file_mirror.py)."""
    global _known
    with _lock:
        root = _root()
        if _known is None or _known[0] != str(root):
            cards: dict[str, tuple[bool, str]] = {}
            for base, closed in ((root / CLOSED, True), (root, False)):
                for child in base.iterdir() if base.is_dir() else ():
                    if child.name.startswith(PREFIX):
                        try:
                            cards[child.name] = (closed, (child / "card.json").read_text(encoding="utf-8"))
                        except OSError:
                            continue
            _known = (str(root), cards)
        return _known[1]


def reset_for_tests() -> None:
    """Nothing the process held in memory is left."""
    global _known
    _known = None


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- the record

def create(tab_id: str, title: str, words: str, *, criteria: str = "", mode: str = "claude", level: str | None = "strong",
           level_why: str = "", agent: str | None = None, kind: str = TASK, importance: float = 0.5, urgent: bool = False,
           matter: str = "", context: str = "", attachments: list[Any] | None = None, after: str = "") -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    if level is not None and level not in LEVELS:        # None: chosen before the first turn (app/task_router.py choose_level)
        raise ValueError(f"level must be one of {', '.join(LEVELS)}")
    if not (words or "").strip():
        raise ValueError("a task needs the words it was given in")
    at = now_iso()
    card = {
        "id": PREFIX + uuid.uuid4().hex[:10], "title": (title or words).strip()[:200], "tab": str(tab_id), "kind": kind,
        "words": [{"at": at, "text": words.strip(), "kind": "task", "given": True}], "criteria": (criteria or "").strip(),
        "mode": mode, "level": level, "levelWhy": level_why, "model": None, "modelMode": None, "raised": None,
        "agent": agent, "importance": float(importance), "urgent": bool(urgent), "matter": matter, "context": context, "after": after,
        "state": QUEUED, "stateWhy": "", "question": None, "done": [], "next": "", "files": [], "result": None, "returns": [],
        "actions": [], "sessions": {}, "account": None, "starts": 0, "silentEnds": 0, "retryAfter": None, "told": None,
        "hasAttachments": bool(attachments), "createdAt": datetime.now().astimezone().isoformat(timespec="microseconds"), "updatedAt": at,     # several tasks of one message keep their order
    }
    with _lock:
        if attachments:
            _write(_root() / card["id"] / "attachments.json", attachments)
        _write(_root() / card["id"] / "card.json", card)
    log_event("engine", "task_created", tab_id=tab_id, task=card["id"], kind=kind, mode=mode, level=level, agent=agent,
              urgent=bool(urgent), title=card["title"][:120])
    return card


def load(card_id: str) -> dict[str, Any] | None:
    card_id = (card_id or "").strip()
    if not is_task_activity(card_id) or "/" in card_id or "\\" in card_id:
        return None
    return _parsed(card_id)


def _parsed(card_id: str) -> dict[str, Any] | None:
    try:
        card = json.loads(_index().get(card_id, (False, ""))[1] or "null")
    except ValueError:
        return None
    return card if isinstance(card, dict) and card.get("id") == card_id else None


def change(card_id: str, fn: "Callable[[dict[str, Any]], Any] | None" = None, **fields: Any) -> dict[str, Any] | None:
    """Reads the card, applies the change and writes it, under one lock. None when there is no such card."""
    with _lock:
        card = load(card_id)
        if card is None:
            return None
        if fn is not None:
            fn(card)
        card.update(fields)
        card["updatedAt"] = now_iso()
        _write(folder(card_id) / "card.json", card)
        return card


def attachments_of(card: dict[str, Any]) -> list[Any]:
    data = _read(folder(card["id"]) / "attachments.json") if card.get("hasAttachments") else None
    return data if isinstance(data, list) else []


def add_attachments(card_id: str, attachments: list[Any]) -> None:
    if not attachments:
        return
    with _lock:
        card = load(card_id)
        if card is not None:
            _write(folder(card_id) / "attachments.json", attachments_of(card) + list(attachments))
            change(card_id, hasAttachments=True)


def all_open() -> list[dict[str, Any]]:
    """Every open card, in the order they are worked on (order_key)."""
    cards = [_parsed(card_id) for card_id, (closed, _text) in list(_index().items()) if not closed]
    return sorted((c for c in cards if c and c.get("state") in OPEN_STATES), key=order_key)


def order_key(card: dict[str, Any]) -> tuple:
    """Urgent first, then the more important, then the older."""
    return (not card.get("urgent"), -float(card.get("importance") or 0), card.get("createdAt") or "", card["id"])


def open_of_tab(tab_id: str) -> list[dict[str, Any]]:
    """The owner's tasks of this tab that are not finished."""
    return [c for c in all_open() if c["tab"] == str(tab_id) and c["kind"] == TASK]


def open_of_agent(agent_id: str) -> list[dict[str, Any]]:
    return [c for c in all_open() if c.get("agent") == agent_id]


def closed_of_tab(tab_id: str, limit: int = CLOSED_SHOWN) -> list[dict[str, Any]]:
    cards = [_parsed(card_id) for card_id, (closed, _text) in list(_index().items()) if closed]
    mine = [c for c in cards if c and c.get("tab") == str(tab_id) and c.get("kind") == TASK]
    return sorted(mine, key=lambda c: c.get("updatedAt") or "", reverse=True)[:limit]


# ---------------------------------------------------------------- its life

def set_state(card_id: str, state: str, why: str = "", **fields: Any) -> dict[str, Any] | None:
    if state not in STATES:
        raise ValueError(f"no such state: {state}")
    before = load(card_id)
    if before is None:
        return None
    if before["state"] in (DONE, CANCELLED):
        return before          # a closed task is not opened again: the owner's next word on it is a new task
    card = change(card_id, state=state, stateWhy=why, **fields)
    if before["state"] != state:
        log_event("engine", "task_state", tab_id=before["tab"], task=card_id, prev=before["state"], new=state, why=why[:200])
    if state in (DONE, CANCELLED):
        _close(card_id)
    return card


def _close(card_id: str) -> None:
    """A closed task of the owner's stays; an agent's own routine (a check of the clock, a message) has its journal for that."""
    with _lock:
        source, target = _root() / card_id, _root() / CLOSED / card_id
        if (load(card_id) or {}).get("kind") in (MESSAGE, DUTY):
            shutil.rmtree(source, ignore_errors=True)
            _index().pop(card_id, None)
            return
        if source.is_dir() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(source), str(target))
                _index()[card_id] = (True, _index()[card_id][1])
            except OSError as exc:       # the card is closed where it is; all_open leaves it out by its state
                log_event("engine", "task_close_move_failed", task=card_id, error=str(exc)[:200])


def add_words(card_id: str, text: str, given: bool = False) -> dict[str, Any] | None:
    """More words of the owner on this task, as he wrote them. given: the running executor has them already. Words that came
    while a question stood keep it beside them: a bare "yes" means nothing to a later session without it."""
    def add(card: dict[str, Any]) -> None:
        word = {"at": now_iso(), "text": text.strip(), "kind": "clarification", "given": given}
        if card["state"] == WAITING_OWNER and card.get("question"):
            word.update(kind="answer", to=card["question"].get("text"))
        card["words"].append(word)

    return change(card_id, add)


def words_text(words: list[dict[str, Any]]) -> str:
    return "\n".join(f"[{w['at']}] " + (f"(answering your question: {w['to']}) " if w.get("to") else "") + w["text"] for w in words)


def ungiven(card: dict[str, Any]) -> list[dict[str, Any]]:
    return [w for w in card.get("words") or [] if not w.get("given")]


def mark_given(card_id: str, words: list[dict[str, Any]]) -> None:
    """These words are with the executor now; what came after them is not."""
    given = {(w["at"], w["text"]) for w in words}

    def mark(card: dict[str, Any]) -> None:
        for w in card["words"]:
            if (w["at"], w["text"]) in given:
                w["given"] = True

    change(card_id, mark)


def note_step(card_id: str, done: str = "", next_step: str = "", files: list[str] | None = None) -> dict[str, Any] | None:
    """Where the executor is: what it has just finished, what comes next, which files hold the work."""
    def step(card: dict[str, Any]) -> None:
        card["silentEnds"] = 0
        if done.strip():
            card["done"] = (card["done"] + [{"at": now_iso(), "text": done.strip()[:1500]}])[-DONE_STEPS_KEPT:]
        card["next"] = next_step.strip()[:1500]
        for f in files or []:
            if f and f not in card["files"]:
                card["files"].append(f)

    return change(card_id, step)


# ---------------------------------------------------------------- what is done once: sends, publications, payments

def action_key(tool: str, args: dict[str, Any]) -> str:
    raw = f"{tool} {json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def begin_action(card_id: str, tool: str, args: dict[str, Any]) -> str | None:
    """Written before the call goes out. Returns why it must not go ("" never): this very call already went in this task,
    or it was begun and nothing says how it ended. An equal call within one run of the task is let through."""
    key = action_key(tool, args)
    refusal: list[str] = []

    def begin(card: dict[str, Any]) -> None:
        for a in card["actions"]:
            if a["key"] != key or a["state"] == "failed":
                continue
            if a["state"] == "done":
                if card["kind"] not in (TASK, OWN) or a.get("run") == card["starts"]:
                    continue          # the session that made it knows of it; two equal messages in a row can be meant
                refusal.append(f"this very {tool} was already made in this task at {a['at']} and went through. Do not make it again.")
            else:
                refusal.append(f"this very {tool} was begun in this task at {a['at']} and its outcome is not known. Do not make "
                               "it again: look whether it went through (the sent messages, the page, the account); if that "
                               "cannot be seen, ask with task_ask.")
            return
        card["actions"].append({"key": key, "tool": tool, "state": "started", "at": now_iso(), "run": card["starts"],
                                "what": json.dumps(args or {}, ensure_ascii=False, default=str)[:400]})

    if change(card_id, begin) is None:
        return None
    return refusal[0] if refusal else None


def end_action(card_id: str, tool: str, args: dict[str, Any], ok: bool) -> None:
    key = action_key(tool, args)

    def end(card: dict[str, Any]) -> None:
        for a in reversed(card["actions"]):
            if a["key"] == key and a["state"] == "started":
                a["state"] = "done" if ok else "failed"
                a["endedAt"] = now_iso()
                return

    change(card_id, end)


def actions_text(card: dict[str, Any]) -> str:
    words = {"done": "went through", "started": "OUTCOME NOT KNOWN", "failed": "failed"}
    return "\n".join(f"- {a['at']} {a['tool']}: {words.get(a['state'], a['state'])}: {a.get('what') or ''}"
                     for a in card.get("actions") or [])


# ---------------------------------------------------------------- its model

def rung_of(level: str, count: int) -> int:
    """The level's place on a ladder of `count` models, cheapest first."""
    from app.claude_ladder import main_rung

    if level == "strongest":
        return count - 1
    return 0 if level == "light" else main_rung(count)


# ---------------------------------------------------------------- how the dialogue sees them

_STATE_WORDS = {
    QUEUED: "waits its turn", WORKING: "being worked on", WAITING_OWNER: "waits for the user's answer",
    WAITING_LIMIT: "paused: the AI limit is used up", ACCEPTANCE: "finished, waits for your check", DONE: "done",
    CANCELLED: "cancelled",
}


def who_text(card: dict[str, Any]) -> str:
    if not card.get("agent"):
        return "a worker of yours"
    from app import akinakes_agents

    rec = akinakes_agents.load(card["agent"])
    return f"agent \"{rec['name']}\"" if rec else f"agent {card['agent']} (deleted)"


def line(card: dict[str, Any]) -> str:
    text = f"- {card['id']} \"{card['title'][:DIGEST_TITLE_CHARS]}\" ({who_text(card)}, {card['mode']}): {_STATE_WORDS[card['state']]}"
    if card.get("stateWhy"):
        text += f" ({card['stateWhy']})"
    if card["state"] == WAITING_OWNER and card.get("question"):
        text += f"; question: {str(card['question'].get('text') or '')[:400]}"
    if card.get("done"):
        text += f"; last finished: {card['done'][-1]['text'][:300]}"
    if card.get("after") and card["state"] == QUEUED and (load(card["after"]) or {}).get("state") in OPEN_STATES:
        text += f"; starts when {card['after']} is closed"
    if card.get("next") and card["state"] in (QUEUED, WORKING, WAITING_LIMIT):
        text += f"; next: {card['next'][:300]}"
    if card["state"] in (DONE, CANCELLED):
        text += f"; closed {card['updatedAt']}"
    return text


def digest(tab_id: str, closed: bool = False) -> str:
    """What the dialogue knows of its tasks without disturbing those who do them. "" when there are none."""
    lines = [line(c) for c in open_of_tab(tab_id)]
    if closed:
        lines += [line(c) for c in closed_of_tab(tab_id)]
    return "\n".join(lines)


def full_text(card: dict[str, Any]) -> str:
    """The whole card in words: what a new session of its executor starts from, and what the dialogue checks by."""
    words = words_text(card["words"])
    done = "\n".join(f"- {d['at']}: {d['text']}" for d in card["done"]) or "(nothing yet)"
    parts = [f"TASK {card['id']}: {card['title']}", f"THE USER'S OWN WORDS, in order (later words stand over earlier ones):\n{words}",
             f"IT IS ACCEPTED WHEN:\n{card['criteria'] or '(what the words above ask for is done and checked)'}"]
    if card.get("context"):
        parts.append(f"WHAT WAS KNOWN WHEN IT WAS GIVEN (a hint, not an order):\n{card['context']}")
    parts.append(f"DONE SO FAR:\n{done}")
    if card.get("next"):
        parts.append(f"NEXT STEP:\n{card['next']}")
    if card.get("files"):
        parts.append("FILES OF THE WORK:\n" + "\n".join(f"- {f}" for f in card["files"]))
    if card.get("actions"):
        parts.append(f"SENT, PUBLISHED OR PAID IN THIS TASK (never repeat one that went through or whose outcome is not known):\n{actions_text(card)}")
    if card.get("returns"):
        parts.append("SENT BACK AFTER A CHECK:\n" + "\n".join(f"- {r['at']}: {r['text']}" for r in card["returns"]))
    q = card.get("question")
    if q:
        parts.append(f"QUESTION PUT TO THE USER: {q.get('text')}")
    if card.get("result"):
        parts.append(f"RESULT HANDED IN ({card['result']['at']}):\n{card['result']['text']}")
    return "\n\n".join(parts)
