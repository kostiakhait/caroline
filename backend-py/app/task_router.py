"""What becomes of the owner's message (the owner, 2027-01-01: «Если вкладка решает несколько задач, каждая из них должна идти
своим исполнителем», «Причем если на эту задачу нет отдельного агента»).

Before a message of the owner's reaches the dialogue, a microagent (task.route) says what it is: talk, a new task and who does
it, or a word on a task already given. What it says is done here, by code, at once: the card is made, the words go into the
running work, a cancelled task is cut off. The dialogue then only says so in its own words (note), with its short context.

When the judge does not answer, nothing is handed over and the dialogue works as it always did, its task tools at hand."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app import akinakes_agents, memory_advisor, task_cards, task_executors, task_model
from app import workspace_dir as _ws
from app.logging_setup import log_event

CONTEXT_MAX_CHARS = 14000
DIALOGUE_LINES = 12
PURPOSE_CHARS = 700


@dataclass
class Routed:
    """note: what goes to the dialogue with the message. handed: the work is somebody else's now, the dialogue does none of it."""

    note: str = ""
    handed: bool = False


def applies(tab_id: str, headless: bool) -> bool:
    from app import pseudo_tab

    return not headless and not pseudo_tab.is_pseudo_tab_id(tab_id) and task_executors.ready() and task_model.enabled(tab_id)


async def _ask(name: str, module: str, data: dict[str, Any]) -> dict[str, Any] | None:
    from app.plugins.voice_api import _run_local_microagent

    try:
        result = await _run_local_microagent(name, module, data)
    except Exception as exc:  # noqa: BLE001 -- no verdict
        log_event("engine", "task_microagent_failed", agent=name, error=str(exc)[:200], error_type=type(exc).__name__)
        return None
    if (result or {}).get("status") != "ok":
        log_event("engine", "task_microagent_undecided", agent=name, error=str((result or {}).get("error"))[:200])
        return None
    return result.get("output") or None


async def choose_level(card: dict[str, Any]) -> dict[str, Any]:
    """How strong a model the task needs, decided once, before its first turn. Not decided: an ordinary strong one."""
    if card.get("level"):
        return card
    from app.microagents.task_model import TASK_MODEL

    output = await _ask(TASK_MODEL, "app.microagents.task_model", {"task": task_cards.full_text(card)}) or {}
    level = output.get("level") if output.get("level") in task_cards.LEVELS else "strong"
    why = str(output.get("why") or "not decided")[:300]
    log_event("engine", "task_level_chosen", tab_id=card["tab"], task=card["id"], level=level, why=why)
    return task_cards.change(card["id"], level=level, levelWhy=why) or card


def _agents() -> list[dict[str, Any]]:
    return [{"id": a["id"], "name": a["name"], "purpose": a["purpose"][:PURPOSE_CHARS], "conditions": (a.get("conditions") or "")[:PURPOSE_CHARS],
             "state": "suspended" if a.get("state") == "suspended" else "active"} for a in akinakes_agents.all_agents()]


_HANDED = ("The work itself is already handed over and is being done apart from this conversation: do NONE of it here, call no tool for it. "
           "Say to the user in one or two sentences of your own, as it is with your own work, ")
_VOICE = (" You speak for yourself; never mention workers, routing, cards, task numbers or this note. Do not promise a time.")


def _note(text: str, tab_id: str) -> str:
    digest = task_cards.digest(tab_id)
    return f"{task_model.NOTE_HEADER} {text}" + (f"\n\nYour tasks now (for you, not for the user):\n{digest}" if digest else "")


def new_task(tab_id: str, title: str, words: str, *, criteria: str = "", agent_id: str = "", mode: str = "", urgent: bool = False,
             after: str = "", matter: str = "", importance: float = 0.5, context: str = "", attachments: list[Any] | None = None,
             level: str | None = None) -> tuple[dict[str, Any], str]:
    """Makes the card and says to the dialogue how it stands: (card, words for the dialogue)."""
    from app.durability import load_chat_mode

    rec = akinakes_agents.load(agent_id) if agent_id else None
    busy = None
    if rec is not None:
        busy = next((c for c in task_cards.open_of_agent(rec["id"]) if c["kind"] == task_cards.TASK
                     and c["state"] in (task_cards.WORKING, task_cards.QUEUED, task_cards.WAITING_LIMIT)), None)
    card = task_cards.create(
        tab_id, title, words, criteria=criteria, mode=rec["mode"] if rec else (mode or load_chat_mode(str(_ws.WORKSPACE_DIR), tab_id)),
        level=level, agent=rec["id"] if rec else None, importance=importance, urgent=urgent, matter=matter,
        context=context[:CONTEXT_MAX_CHARS], attachments=attachments, after=after)
    if rec is not None and rec.get("state") == "suspended":
        task_cards.set_state(card["id"], task_cards.WAITING_OWNER, task_executors.AGENT_SUSPENDED)
        return card, (f"that this work belongs to your agent \"{rec['name']}\", which is suspended, and ask whether to switch it on for this or to do "
                      f"the task without it. Nothing is started until they answer. On: agent_resume ({rec['id']}), the task then starts by itself. Without "
                      f"it: task_move (task={card['id']}, to=worker).")
    if akinakes_agents.stopped():
        return card, ("that the task is taken but everything is stopped on their word, so it starts when they say to go on (resume_everything).")
    if after and (before := task_cards.load(after)) is not None and before["state"] in task_cards.OPEN_STATES:
        return card, f"that you take it up as soon as \"{before['title']}\" is finished, since it needs its result."
    if busy is not None and not urgent:
        return card, (f"that you take it up right after what is being done now (\"{busy['title']}\"); if they want this one first, they only have to "
                      f"say so (then: task_urgent, task={card['id']}).")
    return card, "that you have taken it on (what exactly you understood you are to do, in a few words) and will report when it is done."


def _say_all(cards: list[dict[str, Any]], message: str, attachments: list[Any]) -> str:
    return "; ".join(f"\"{c['title']}\": {task_executors.say(c['id'], message, attachments)}" for c in cards) or "there was nothing to pass it to"


def _targets(task_id: str, open_cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if task_id != "*":
        return [c for c in open_cards if c["id"] == task_id]
    return open_cards


def _already_taken(message: str, open_cards: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The message a restart interrupted comes again: the task it gave is open already, or its words are on a card."""
    return next((c for c in open_cards if any(w["text"] == message for w in c["words"])), None)


async def route(tab_id: str, message: str, *, dialogue: list[str] | None = None, context: str = "",
                attachments: list[Any] | None = None, resumed: bool = False) -> Routed:
    """resumed: the message is given again after a restart."""
    message, attachments = (message or "").strip(), list(attachments or [])
    matter = memory_advisor.take_route(tab_id)
    message = str(matter.get("text") or "").strip() or message      # one task of a message that held several
    attachments = attachments or list(matter.get("attachments") or [])
    if not message:
        return Routed()
    open_cards = task_cards.open_of_tab(tab_id)
    if resumed and (taken := _already_taken(message, open_cards)) is not None:
        return Routed(_note(f"This message of the user's was already taken before an interruption: it is the task \"{taken['title']}\", which goes on by "
                            "itself. " + _HANDED + "that you are on it, unless the conversation shows you already said so: then reply exactly [[NO_UPDATE]]."
                            + _VOICE, tab_id), True)
    closed = task_cards.closed_of_tab(tab_id)
    from app.microagents.task_route import TASK_ROUTE

    output = await _ask(TASK_ROUTE, "app.microagents.task_route", {
        "message": message, "dialogue": memory_advisor.labeled_dialogue(tab_id, dialogue or [], DIALOGUE_LINES),
        "matter": str(matter.get("matter") or ""), "open": [{"id": c["id"], "text": task_cards.line(c)} for c in open_cards],
        "closed": [{"id": c["id"], "text": task_cards.line(c)} for c in closed], "agents": _agents()})
    if output is None:
        return Routed()
    action, task_id = output["action"], str(output.get("task_id") or "")
    log_event("engine", "task_routed", tab_id=tab_id, action=action, task=task_id or None, agent=output.get("agent_id") or None,
              why=str(output.get("why") or "")[:200])
    chosen = _targets(task_id, open_cards)
    if action == "clarify" and chosen:
        if task_id == "*":          # "go on": said to those that wait for a word, when there are such
            chosen = [c for c in chosen if c["state"] == task_cards.WAITING_OWNER] or chosen
        became = _say_all(chosen, message, attachments)
        return Routed(_note(f"The user's message is about work under way and was passed on, as they wrote it ({became}). " + _HANDED
                            + "that it is taken into account, naming what." + _VOICE
                            + " If it says above that an agent is suspended, tell them that and ask as it says.", tab_id), True)
    if action == "cancel" and chosen:
        for card in chosen:
            task_executors.cancel(card["id"])
        return Routed(_note("On the user's word this work is stopped for good: " + "; ".join(f"\"{c['title']}\"" for c in chosen) + ". "
                            + "".join(f"\n\nWhat had been done:\n{task_cards.full_text(c)}" for c in chosen if c.get("done") or c.get("actions"))
                            + "\n\nSay so in one sentence; name what cannot be taken back (something already sent or published), if there is any."
                            + _VOICE, tab_id), True)
    if action == "progress":
        cards = chosen or [c for c in closed if c["id"] == task_id] or open_cards or closed
        full = task_cards.full_text(cards[0]) if len(cards) == 1 else "" if open_cards else "\n".join(task_cards.line(c) for c in cards)
        return Routed(_note("The user asks how the work goes. Answer from what is below; do not do the work here and do not guess what is not there."
                            + (f"\n\n{full}" if full else "") + _VOICE, tab_id))
    if action == "unclear":
        return Routed(_note("It is not clear which of your tasks below the user means. Ask them in one short question, naming the matters, and do nothing else."
                            + _VOICE, tab_id), True)
    if action == "new":
        known = context
        if task_id and (old := next((c for c in closed if c["id"] == task_id), None)) is not None:
            known = f"THE USER RETURNS TO A TASK THAT WAS CLOSED. Its card:\n{task_cards.full_text(old)}\n\n{context}"
        card, standing = new_task(
            tab_id, str(output.get("title") or ""), message, criteria=str(output.get("criteria") or ""), agent_id=str(output.get("agent_id") or ""),
            urgent=bool(output.get("urgent")), after=str(output.get("after") or ""), matter=str(matter.get("matter") or ""),
            importance=float(matter.get("importance") or 0.5), context=known, attachments=attachments)
        task_executors.kick()
        return Routed(_note(f"The user's message is a new task, \"{card['title']}\". " + _HANDED + standing + _VOICE
                            + " If something only they can tell is missing for it, ask that one thing in the same reply; their answer goes to the work by itself.",
                            tab_id), True)
    return Routed()
