"""tasks -- Caroline's tasks (app/task_cards.py, app/task_executors.py).

Two kinds of caller. Caroline in her dialogue with the owner gives tasks out, passes his words on, accepts or returns results,
cancels. Whoever does a task (a worker made for it, or an Akinakes agent in the round the task has) writes its steps, asks,
and hands the result in; it reaches no other task."""

from __future__ import annotations

from typing import Any

from app import akinakes_agents, pseudo_tab, task_cards, task_executors, task_model, task_router
from app.plugins.loader import Plugin, PluginTool
from app.session_context import get_sessions_getter, get_tab_id


def _err(text: str) -> dict[str, Any]:
    return {"text": text, "is_error": True}


def _tab() -> str:
    return get_tab_id() or "1"


def _own_card() -> dict[str, Any] | None:
    """The task the calling session works on, or None for a dialogue."""
    return task_model.card_of_tab(_tab())


def _background() -> bool:
    return pseudo_tab.is_pseudo_tab_id(_tab())


_DIALOGUE_ONLY = "Only the conversation with the user does this. Your own task is yours through task_step, task_ask and task_result."


def _card(args: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The open task of this tab the call names."""
    if _background():
        return None, _err(_DIALOGUE_ONLY)
    card = task_cards.load(str(args.get("task") or ""))
    if card is None or card["kind"] != task_cards.TASK or card["tab"] != _tab():
        return None, _err(f"No task {args.get('task')} in this conversation. Yours:\n{task_cards.digest(_tab(), closed=True) or '(none)'}")
    if card["state"] not in task_cards.OPEN_STATES:
        return None, _err(f"This task is closed ({card['state']}). What is wanted now is a new task (task_start).")
    return card, None


def _handed_over() -> None:
    """The work of this turn is with somebody else: the dialogue's short reply is its whole answer and is not checked for it."""
    getter = get_sessions_getter()
    session = getter(_tab()) if getter else None
    if session is not None:
        session._turn_handed = True
        if getattr(session, "_ladder", None) is not None:
            session._ladder.handed = True


# ---------------------------------------------------------------- the dialogue

async def task_list(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _background():
        return _err(_DIALOGUE_ONLY)
    return {"text": task_cards.digest(_tab(), closed=True) or "No tasks."}


async def task_show(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _background():
        card = _own_card()
        return {"text": task_cards.full_text(card)} if card else _err("You have no task of your own in this session.")
    card = task_cards.load(str(args.get("task") or ""))
    if card is None or card["tab"] != _tab():
        return _err(f"No task {args.get('task')} in this conversation.")
    return {"text": f"{task_cards.line(card)}\n\n{task_cards.full_text(card)}"}


async def task_start(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    if _background():
        return _err(_DIALOGUE_ONLY)
    if not task_executors.ready():
        return _err("Tasks cannot be handed out here; do the work yourself.")
    words, title = str(args.get("words") or "").strip(), str(args.get("title") or "").strip()
    if not words or not title:
        return _err("A task needs title and words (what the user asked, as they said it).")
    agent_id = ""
    if args.get("agent"):
        rec = akinakes_agents.find(str(args["agent"]))
        if rec is None:
            return _err(f"No agent {args['agent']}.")
        agent_id = rec["id"]
    mode = str(args.get("mode") or "")
    if mode and mode not in task_cards.MODES:
        return _err(f"mode must be one of {', '.join(task_cards.MODES)}")
    after = str(args.get("after") or "")
    if after and task_cards.load(after) is None:
        return _err(f"No task {after}.")
    card, standing = task_router.new_task(_tab(), title, words, criteria=str(args.get("criteria") or ""), agent_id=agent_id, mode=mode,
                                          urgent=bool(args.get("urgent")), after=after, context=str(args.get("context") or ""))
    _handed_over()
    task_executors.kick()
    return {"text": f"Task {card['id']} \"{card['title']}\" is handed over. Do none of it here. Tell the user in a sentence or two {standing}"}


async def task_message(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card, e = _card(args)
    if e:
        return e
    text = str(args.get("text") or "").strip()
    if not text:
        return _err("Give text: the user's words as they said them.")
    became = task_executors.say(card["id"], text)
    _handed_over()
    return {"text": f"\"{card['title']}\": {became}."}


async def task_cancel(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card, e = _card(args)
    if e:
        return e
    task_executors.cancel(card["id"], str(args.get("why") or ""))
    return {"text": f"\"{card['title']}\" is stopped for good. What it had already sent or published stays:\n{task_cards.actions_text(card) or '(nothing)'}"}


async def task_accept(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card, e = _card(args)
    if e:
        return e
    if card["state"] != task_cards.ACCEPTANCE:
        return _err(f"There is no result to accept yet: {task_cards.line(card)}")
    task_executors.accept(card["id"])
    _handed_over()
    return {"text": f"\"{card['title']}\" is closed as done. Now tell the user what came out and where it is."}


async def task_return(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card, e = _card(args)
    if e:
        return e
    what = str(args.get("what") or "").strip()
    if not what:
        return _err("Say exactly what is wrong (what).")
    if card["state"] != task_cards.ACCEPTANCE:
        return _err(f"There is no result of this task to send back: {task_cards.line(card)}")
    became = task_executors.send_back(card["id"], what)
    _handed_over()
    return {"text": f"\"{card['title']}\": {became}. The user need not hear of it: reply exactly [[NO_UPDATE]]."}


async def task_move(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card, e = _card(args)
    if e:
        return e
    return {"text": f"\"{card['title']}\": {task_executors.move(card['id'], str(args.get('to') or '').strip().lower())}."}


async def task_urgent(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card, e = _card(args)
    if e:
        return e
    task_executors.make_urgent(card["id"])
    return {"text": f"\"{card['title']}\" goes first now" + ("; what its agent is doing stops at its next written step and goes on after it." if card.get("agent") else ".")}


# ---------------------------------------------------------------- whoever does a task

_NO_TASK = "This session has no task card. In a conversation with the user, work is given out with task_start."


async def task_step(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card = _own_card()
    if card is None:
        return _err(_NO_TASK)
    done, next_step = str(args.get("done") or ""), str(args.get("next") or "")
    if not done.strip() and not next_step.strip():
        return _err("Say what is done (done), what comes next (next), or both.")
    task_cards.note_step(card["id"], done, next_step, [str(f) for f in args.get("files") or []])
    why = task_executors.at_step(card["id"])
    if why:
        return {"text": f"Written. Stop here and end your turn now: {why}."}
    new = task_cards.ungiven(task_cards.load(card["id"]) or card)
    if new and card["state"] == task_cards.WORKING:
        task_cards.mark_given(card["id"], new)
        return {"text": f"Written. New words of the user on this task (they stand over what was said before):\n{task_cards.words_text(new)}"}
    return {"text": "Written."}


async def task_ask(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card = _own_card()
    if card is None:
        return _err(_NO_TASK)
    if card["kind"] != task_cards.TASK:
        return _err("This is your own work, not a task of the user's: a question only they can settle goes with agent_ask_owner.")
    question = str(args.get("question") or "").strip()
    if not question:
        return _err("Give the question, whole.")
    if card["state"] != task_cards.WORKING:
        return _err(f"This task is not being worked on now: {task_cards.line(card)}. End your turn.")
    task_executors.ask(card["id"], question)
    return {"text": "The question goes to the user. End your turn now; the answer brings you back to this very place."}


async def task_result(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    card = _own_card()
    if card is None:
        return _err(_NO_TASK)
    text = str(args.get("text") or "").strip()
    if not text:
        return _err("Say what came out, where it is, and what is not done.")
    if card["kind"] in (task_cards.MESSAGE, task_cards.DUTY):
        task_cards.note_step(card["id"], text, "")
        return {"text": "Written. This matter is closed when the round ends."}
    if card["state"] != task_cards.WORKING:
        return _err(f"This task is not being worked on now: {task_cards.line(card)}. End your turn.")
    task_executors.hand_in(card["id"], text, [str(f) for f in args.get("files") or []])
    return {"text": "Handed in. End your turn now." if card["kind"] == task_cards.TASK else "Closed. End your turn now."}


async def task_open(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    tab = _tab()
    agent = pseudo_tab.activity_id_from_pseudo(tab) if _background() else ""
    rec = akinakes_agents.load(agent) if akinakes_agents.is_agent_activity(agent) else None
    if rec is None:
        return _err("Only an agent opens a line of work of its own. In a conversation with the user: task_start.")
    title, words = str(args.get("title") or "").strip(), str(args.get("words") or "").strip()
    if not title or not words:
        return _err("Give title and words (what is to be done, whole: the new session knows nothing else of it).")
    card = task_cards.create(rec["tabId"], title, words, criteria=str(args.get("criteria") or ""), mode=rec["mode"], level=None,
                             agent=rec["id"], kind=task_cards.OWN)
    return {"text": f"Opened ({card['id']}): it starts in a session of its own after this round. Leave this work to it."}


_USAGE = "\n\n".join((
    "You talk with the user here; you do not do long work here. Every task (several steps, tools, files, pages, letters, code, a "
    "model, research) is done apart from the conversation: by the agent whose line of work it is, or by a worker made for that one task. "
    "Most messages are sorted before they reach you: a note beginning \"" + task_model.NOTE_HEADER + "\" then says what was handed over. What was not, and turns out to be "
    "such work, you hand over yourself with task_start. Yourself, here and at once: a question you can answer from what you know or "
    "with one or two look-ups, one reminder, one fact to remember.",
    "task_start: words = what the user asked, AS THEY SAID IT, with what they added since; criteria = what must be true for it to be finished, taken only "
    "from what they asked; context = what you know that the work needs (it does not see this conversation). Two tasks in one message: two "
    "calls. agent = an agent's id or name, only when the work belongs to its purpose.",
    "The user's words on a task under way go to it with task_message, as they said them (a correction, an answer to its question, a go-ahead). Their "
    "\"stop it\", \"no longer needed\" is task_cancel. \"This one first\" is task_urgent. task_move only on their word: to another AI mode (claude, "
    "openai, sw), or to worker when they want it done without its agent. When you cannot tell which task they mean, ask, in one short question.",
    "How a task stands you see in the list the notes carry, in task_list and task_show; that is what you answer from when they ask. Never "
    "guess and never say a thing is done that is not.",
    "A result comes to you to be checked (a note says so). Check it yourself against the user's words, then task_accept or task_return, and only then tell them. "
    "All of it is your own work in their eyes: never mention workers, cards, task numbers or how the work is arranged. Name the matter first, so they know "
    "which of their requests you mean; one matter in one message, one question at a time.",
    "Whoever does a task has for it: task_step (after each step worth keeping), task_ask (what only the user can settle), task_result (finished), task_show (its card). "
    "An agent also has task_open, for a large line of work of its own.",
))

_S = {"type": "string"}
_LIST = {"type": "array", "items": {"type": "string"}}


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


PLUGIN = Plugin(
    name="tasks",
    description="The user's tasks: hand out, pass their words on, check and accept results, cancel; steps, questions and results of the one who does a task",
    usage_instructions=_USAGE,
    always_loaded=True,
    tools=[
        PluginTool("task_start", "Hand a new task over to be done apart from this conversation. words: what the user asked, as they said it; "
                   "criteria: when it is finished; context: what you know that it needs; agent: an agent's id or name when the work is its; mode: only "
                   "when the user named one (claude, openai, sw); urgent; after: a task whose result it needs first.",
                   _schema({"title": _S, "words": _S, "criteria": _S, "context": _S, "agent": _S, "mode": _S, "urgent": {"type": "boolean"},
                            "after": _S}, ["title", "words"]), task_start),
        PluginTool("task_list", "The tasks of this conversation: open and last closed, how each stands.", {}, task_list),
        PluginTool("task_show", "One task whole: the user's words, criteria, steps, files, sends, question, result. Whoever does a task: your own card (no task=).",
                   _schema({"task": _S}, []), task_show),
        PluginTool("task_message", "Pass the user's words to a task under way, as they said them (a correction, an answer, a go-ahead). Running work gets them at once.",
                   _schema({"task": _S, "text": _S}, ["task", "text"]), task_message),
        PluginTool("task_cancel", "The user no longer wants a task: the work is cut off at once and the task is closed.",
                   _schema({"task": _S, "why": _S}, ["task"]), task_cancel),
        PluginTool("task_accept", "You checked a task's result yourself and it is what was asked: the task is done.", _schema({"task": _S}, ["task"]), task_accept),
        PluginTool("task_return", "The result is not what was asked: exactly what is wrong; the work goes on in its own session.",
                   _schema({"task": _S, "what": _S}, ["task", "what"]), task_return),
        PluginTool("task_move", "On the user's word only: to = claude, openai or sw (another AI mode), or worker (without its agent). It goes on from its last step.",
                   _schema({"task": _S, "to": _S}, ["task", "to"]), task_move),
        PluginTool("task_urgent", "On the user's word: this task goes first.", _schema({"task": _S}, ["task"]), task_urgent),
        PluginTool("task_step", "(the one who does a task) Write where you are: done (what is finished now), next (the next step), files (that hold the work). "
                   "After each step worth keeping, and before and after anything that cannot be undone.",
                   _schema({"done": _S, "next": _S, "files": _LIST}, []), task_step),
        PluginTool("task_ask", "(the one who does a task) One question only the user can settle, whole, with the draft word for word if it is about one. Then end your turn.",
                   _schema({"question": _S}, ["question"]), task_ask),
        PluginTool("task_result", "(the one who does a task) It is finished and checked: what came out, where it is, what is not done. Then end your turn.",
                   _schema({"text": _S, "files": _LIST}, ["text"]), task_result),
        PluginTool("task_open", "(agent) Open a large line of work of your own: it gets its own session and goes on until you close it with task_result.",
                   _schema({"title": _S, "words": _S, "criteria": _S}, ["title", "words"]), task_open),
    ],
)
