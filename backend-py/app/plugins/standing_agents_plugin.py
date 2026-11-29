"""standing_agents -- Caroline's long-lived agents and the claims on items (docs/STANDING_AGENTS.md).

Two kinds of caller. Caroline in her dialogue with the owner creates agents, looks at them and acts on them (delete,
correct, stop everything). An agent, inside its own round, writes its notebook, decides how it is woken, sets watches,
asks the owner, finishes, and may create agents of its own. Claims are for both."""

from __future__ import annotations

from typing import Any

from app import agent_claims, pseudo_tab, standing_agents
from app.plugins.loader import Plugin, PluginTool
from app.session_context import get_tab_id


def _caller() -> tuple[str | None, str]:
    """(the agent whose round this is or None for Caroline's own dialogue, the owner's real tab)."""
    tab = get_tab_id() or "1"
    if pseudo_tab.is_pseudo_tab_id(tab):
        activity = pseudo_tab.activity_id_from_pseudo(tab)
        return (activity if standing_agents.is_agent_activity(activity) else None), pseudo_tab.real_tab_id_from_pseudo(tab)
    return None, tab


def _err(text: str) -> dict[str, Any]:
    return {"text": text, "is_error": True}


def _only_agent(caller: str | None) -> dict[str, Any] | None:
    return None if caller else _err("This tool is for an agent inside its own round.")


def _may_act_on(caller: str | None, target: str) -> bool:
    """The owner (Caroline's dialogue) acts on any agent; an agent only on the ones it created, down its tree."""
    return caller is None or (caller != target and standing_agents.is_ancestor(caller, target))


def _describe(rec: dict[str, Any]) -> str:
    run = rec["run"]
    lines = [
        f"agent {rec['id']} \"{rec['title']}\" (created {rec['createdAtIso']}" + (f" by {rec['parent']}" if rec.get("parent") else "") + ")",
        f"brief: {rec['brief']}",
        f"runs: {run['mode']}" + (f", cron {run['cron']}, next {run['nextDueIso']}" if run.get("cron") else "")
        + (f", paused until {run['pausedUntilIso']}" if run.get("pausedUntilIso") else ""),
        f"round {rec['progress']['round']}" + (", in a round now" if rec["progress"].get("inRound") else "")
        + (f", last step: {rec['progress']['step']}" if rec["progress"].get("step") else ""),
    ]
    if rec.get("corrections"):
        lines.append("corrections: " + " | ".join(f"{c['atIso']}: {c['text']}" for c in rec["corrections"]))
    if rec.get("watches"):
        lines.append("watches: " + "; ".join(f"{w['id']} {w['kind']} {w['target']} every {w['intervalS']}s" for w in rec["watches"]))
    kids = standing_agents.children_of(rec["id"])
    if kids:
        lines.append("created agents: " + ", ".join(f"{k['id']} \"{k['title']}\"" for k in kids))
    return "\n".join(lines)


async def agent_create(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, tab = _caller()
    try:
        rec = standing_agents.create(args["brief"], args.get("title"), tab_id=tab, parent=caller, mode=args.get("mode"), cron=args.get("cron"))
    except ValueError as exc:
        return _err(str(exc))
    return {"text": f"Created agent {rec['id']} \"{rec['title']}\". It starts at the loop's next tick (within {int(standing_agents.TICK_S)} s).\n{_describe(rec)}"}


async def agent_list(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return {"text": standing_agents.overview()}


async def agent_show(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rec = standing_agents.load(args["id"])
    if rec is None:
        return _err(f"No agent {args['id']}.")
    notebook = standing_agents.notebook_text(rec["id"])
    return {"text": _describe(rec) + "\n\nNotebook (last part):\n" + notebook[-4000:]}


async def agent_delete(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if standing_agents.load(args["id"]) is None:
        return _err(f"No agent {args['id']}.")
    if not _may_act_on(caller, args["id"]):
        return _err("An agent deletes only the agents it created (it removes itself with agent_finish).")
    ids = standing_agents.delete(args["id"])
    return {"text": f"Deleted: {', '.join(ids)}. Their rounds are cut off, their claims released, their notebooks and watches gone. What they already did in the world stays."}


async def agent_correct(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if standing_agents.load(args["id"]) is None:
        return _err(f"No agent {args['id']}.")
    if not _may_act_on(caller, args["id"]):
        return _err("An agent corrects only the agents it created.")
    try:
        standing_agents.correct(args["id"], args["instruction"])
    except ValueError as exc:
        return _err(str(exc))
    return {"text": "The agent has the correction (kept in its brief as the owner's), gets it at once in a round of its own, and decides itself how to carry it out."}


async def stop_everything(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if caller:
        return _err("Only the owner's Caroline stops everything.")
    killed = standing_agents.stop_everything()
    return {"text": f"Everything stopped: {killed['agents']} agent rounds and {killed['reminders']} reminder runs were cut off. Nothing starts until resume_everything. Nothing is deleted."}


async def resume_everything(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if caller:
        return _err("Only the owner's Caroline lets everything go on.")
    standing_agents.resume_everything()
    return {"text": "Everything goes on from the points where it was stopped."}


async def agent_note(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    standing_agents.append_note(caller, args["text"], args.get("step"))
    return {"text": "Written to your notebook."}


async def agent_set_run(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    try:
        rec = standing_agents.set_run(caller, args["mode"], cron=args.get("cron"), wake_at_iso=args.get("wake_at_iso"), pause_until_iso=args.get("pause_until_iso"))
    except ValueError as exc:
        return _err(str(exc))
    run = rec["run"]
    return {"text": f"You run: {run['mode']}" + (f", cron {run['cron']}, next {run['nextDueIso']}" if run.get("cron") else "")
            + (f", paused until {run['pausedUntilIso']}" if run.get("pausedUntilIso") else "") + "."}


async def agent_watch(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    extra = {k: args[k] for k in ("query", "ref") if args.get(k)}
    try:
        watch = standing_agents.add_watch(caller, args["kind"], args["target"], int(args.get("interval_s") or 300), extra)
    except ValueError as exc:
        return _err(str(exc))
    return {"text": f"Watching {watch['kind']} {watch['target']} every {watch['intervalS']} s (id {watch['id']}). Set mode 'watch' with agent_set_run if only changes should wake you."}


async def agent_unwatch(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    return {"text": "Watch removed." if standing_agents.remove_watch(caller, args["watch_id"]) else "No such watch."}


async def agent_ask_owner(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    return {"text": standing_agents.ask_owner(caller, args["question"])}


async def agent_finish(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    standing_agents.request_finish(caller, args["summary"])
    return {"text": "Recorded. When this round ends you and the agents you created are removed, and the owner gets your summary."}


async def claim_item(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    owner = caller or agent_claims.MAIN
    try:
        ok, holder = agent_claims.claim(args["key"], owner, args.get("note") or "")
    except ValueError as exc:
        return _err(str(exc))
    if ok:
        return {"text": f"Yours: {args['key']}. Act on it."}
    return {"text": f"Not yours: {args['key']} is held by {holder}. Leave it to them."}


async def release_item(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    owner = caller or agent_claims.MAIN
    return {"text": "Released." if agent_claims.release(args["key"], owner) else "Not held by you."}


async def list_claims(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    text = "\n".join(f"- {k}: {v.get('owner')} since {v.get('atIso')}" for k, v in agent_claims.all_claims().items())
    return {"text": text or "No claims."}


_USAGE = "\n\n".join((
    "A standing agent is for a task that goes on over time: watching something, answering something, keeping something "
    "in order, for days. A one-off job is a worker, a single later check is a reminder; do not make an agent for those.",
    "Before you create an agent, restate the task to the owner in your own words and what you will do with it (how "
    "it runs, what it may touch). Create it only after he has seen that. The brief is the task as he stated it, as "
    "general as he stated it.",
    "The owner has these controls, and only these: look (agent_list shows every agent and reminder with what it has "
    "spent and when it runs next; agent_show), DELETE (agent_delete: the agent and everything tied to it, the agents it "
    "created too; what it already did in the world stays), CORRECT (agent_correct: an instruction, pausing included; the "
    "agent gets it at once and decides itself how to carry it out), and STOP EVERYTHING (stop_everything: every agent "
    "and reminder is cut off now and nothing starts until he says go on, resume_everything). When he says he no longer "
    "wants something followed, delete it. When he says to hold it, correct it. When he says to stop everything, do it "
    "at once, without asking.",
    "Claims: several agents and you yourself may reach the same item (a mail, a chat message, a file, a task). Before "
    "you act on such an item, take it with claim_item (key like \"mail:<message-id>\"); if another holds it, leave it.",
    "Agents never send in the owner's name and never take a financial decision: the code stops both. A question that "
    "needs the owner reaches you as a note from the agent; put it to him.",
))

PLUGIN = Plugin(
    name="standing_agents",
    description="Standing agents that work over days: create, look, delete, correct, stop everything; claims on items",
    usage_instructions=_USAGE,
    # Always at hand: "stop everything" must never wait on a search through the tool groups.
    always_loaded=True,
    tools=[
        PluginTool("agent_create",
                   "Create a standing agent from a brief (restate the task to the owner first). cron (6 fields) makes it periodic; "
                   "without it, it works until finished. Called by an agent, it creates an agent of its own.",
                   {"brief": str, "title": str | None, "cron": str | None, "mode": str | None}, agent_create),
        PluginTool("agent_list", "Every standing agent (as a tree) and every reminder, with what each has spent and when it runs next.", {}, agent_list),
        PluginTool("agent_show", "One agent: brief, corrections, how it runs, where it is, its watches, its created agents, the end of its notebook.", {"id": str}, agent_show),
        PluginTool("agent_delete", "Delete an agent and everything tied to it, the agents it created too (what it already did stays).", {"id": str}, agent_delete),
        PluginTool("agent_correct", "Correct an agent (pausing included): an instruction it gets at once and decides on itself.", {"id": str, "instruction": str}, agent_correct),
        PluginTool("stop_everything", "Cut off every running agent round and reminder now; nothing starts until resume_everything. Nothing is deleted.", {}, stop_everything),
        PluginTool("resume_everything", "Let everything stopped go on from where it was.", {}, resume_everything),
        PluginTool("agent_note", "(agent) Write to your notebook what you saw, did and what is pending; step= says where you are.", {"text": str, "step": str | None}, agent_note),
        PluginTool("agent_set_run", "(agent) How you are woken next: mode cron (with cron), until_finished, or watch; wake_at_iso / pause_until_iso to hold off.",
                   {"mode": str, "cron": str | None, "wake_at_iso": str | None, "pause_until_iso": str | None}, agent_set_run),
        PluginTool("agent_watch", "(agent) Wake on a change of a source: kind url, file, folder, git or mail; target is the page, path, repository or mailbox address.",
                   {"kind": str, "target": str, "interval_s": int | None, "query": str | None, "ref": str | None}, agent_watch),
        PluginTool("agent_unwatch", "(agent) Remove one of your watches.", {"watch_id": str}, agent_unwatch),
        PluginTool("agent_ask_owner", "(agent) Hand a question only the owner can settle (any financial decision first) to him through the main dialogue; once.", {"question": str}, agent_ask_owner),
        PluginTool("agent_finish", "(agent) The task is done: when this round ends you and the agents you created are removed and the owner gets the summary.", {"summary": str}, agent_finish),
        PluginTool("claim_item", "Take an item (a mail, a chat message, a file, a task) before acting on it. Says whether it is yours or someone else's.", {"key": str, "note": str | None}, claim_item),
        PluginTool("release_item", "Give up an item you claimed.", {"key": str}, release_item),
        PluginTool("list_claims", "Every claim: who holds which item.", {}, list_claims),
    ],
)
