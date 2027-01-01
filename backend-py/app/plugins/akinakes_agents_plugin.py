"""akinakes_agents -- Caroline's Akinakes agents (PLAN-AKINAKES-AGENTS section 4) and the claims on items.

Two kinds of caller. Caroline in her dialogue with the owner creates agents, changes them, suspends, resumes and deletes
them, sends them messages over the bus and stops everything. An agent, inside its own round, keeps its journal, memory
and calendar, talks over the bus, asks the owner for a decision, and asks Caroline to create another agent; of the
owner's controls it has only agent_list. Claims are for both."""

from __future__ import annotations

from typing import Any

from app import agent_bus, agent_claims, akinakes_agents, pseudo_tab
from app.plugins.loader import Plugin, PluginTool
from app.session_context import get_tab_id


def _caller() -> tuple[str | None, str]:
    """(the agent whose round this is, or None for Caroline's own dialogue; the owner's real tab)."""
    tab = get_tab_id() or "1"
    if pseudo_tab.is_pseudo_tab_id(tab):
        activity = pseudo_tab.activity_id_from_pseudo(tab)
        return (activity if akinakes_agents.is_agent_activity(activity) else None), pseudo_tab.real_tab_id_from_pseudo(tab)
    return None, tab


def _err(text: str) -> dict[str, Any]:
    return {"text": text, "is_error": True}


def _only_agent(caller: str | None) -> dict[str, Any] | None:
    return None if caller else _err("This tool is for an agent inside its own round.")


def _only_caroline(caller: str | None) -> dict[str, Any] | None:
    return _err("Only Caroline does this; an agent asks her with agent_request_agent or agent_send.") if caller else None


def _target(args: dict[str, Any]) -> dict[str, Any] | None:
    return akinakes_agents.find(str(args.get("id") or args.get("agent") or ""))


def _describe(rec: dict[str, Any]) -> str:
    lines = [
        f"agent {rec['id']} \"{rec['name']}\" ({rec['state']}; created {rec['createdAtIso']}; owner's tab {rec.get('tabId')})",
        f"purpose: {rec['purpose']}",
        f"description: {rec.get('description') or '-'}",
        f"conditions: {rec.get('conditions') or '-'}",
        f"model {rec['mode']}" + (f", never below {rec['minModel']}" if rec.get("minModel") else "") + (f", never above {rec['maxModel']}" if rec.get("maxModel") else "") + f"; idle check every {rec['idleS']} s; fields of work: {', '.join(rec.get('domains') or []) or '-'}",
        f"round {rec['round']}" + (", in a round now" if rec["progress"].get("inRound") else "")
        + (f", last step: {rec['progress']['step']}" if rec["progress"].get("step") else ""),
    ]
    if rec.get("corrections"):
        lines.append("corrections: " + " | ".join(f"{c['atIso']}: {c['text']}" for c in rec["corrections"]))
    if rec.get("calendar"):
        lines.append("calendar: " + "; ".join(f"{e['id']} {e['atIso']}: {e['text']}" for e in rec["calendar"]))
    return "\n".join(lines)


def _int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(value)


# ---------------------------------------------------------------- Caroline's tools

async def agent_create(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, tab = _caller()
    if (e := _only_caroline(caller)):
        return e
    try:
        rec = akinakes_agents.create(
            args["name"], args["purpose"], description=args.get("description") or "", conditions=args.get("conditions") or "",
            mode=args.get("mode") or "claude", idle_s=_int(args.get("idle_s")) or akinakes_agents.DEFAULT_IDLE_S,
            domains=args.get("domains"), tab_id=str(args.get("tab_id") or tab), min_model=args.get("min_model"),
            max_model=args.get("max_model"))
    except (ValueError, TypeError) as exc:
        return _err(str(exc))
    return {"text": f"Created agent {rec['id']} \"{rec['name']}\". Its first round starts within {int(akinakes_agents.TICK_S)} s.\n{_describe(rec)}"}


async def agent_list(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    return {"text": akinakes_agents.overview()}


async def agent_show(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rec = _target(args)
    if rec is None:
        return _err(f"No agent {args.get('id')}.")
    journal = akinakes_agents.journal_text(rec["id"])[-3000:]
    said = "\n".join(f"{m['at']} [{m['kind']}] {m['text'][:300]}" for m in akinakes_agents.monologue(rec["id"], 20))
    bus = "\n".join(f"{m['at']} {m['from']} -> {m['to'] or m['domain']}: {m['text'][:300]}" for m in agent_bus.history(akinakes_agents.uid_of(rec["id"]), 15))
    return {"text": f"{_describe(rec)}\n\nMonologue (latest):\n{said or '-'}\n\nBus:\n{bus or '-'}\n\nJournal (last part):\n{journal}"}


async def agent_update(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_caroline(caller)):
        return e
    rec = _target(args)
    if rec is None:
        return _err(f"No agent {args.get('id')}.")
    try:
        rec = akinakes_agents.update(rec["id"], name=args.get("name"), purpose=args.get("purpose"), description=args.get("description"),
                                     conditions=args.get("conditions"), mode=args.get("mode"), idleS=_int(args.get("idle_s")),
                                     domains=args.get("domains"), tabId=args.get("tab_id"), minModel=args.get("min_model"),
                                     maxModel=args.get("max_model"))
        if args.get("instruction"):
            akinakes_agents.correct(rec["id"], args["instruction"])
    except (ValueError, TypeError) as exc:
        return _err(str(exc))
    return {"text": "Changed.\n" + _describe(akinakes_agents.load(rec["id"]) or rec)}


async def agent_suspend(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_caroline(caller)):
        return e
    rec = _target(args)
    if rec is None:
        return _err(f"No agent {args.get('id')}.")
    akinakes_agents.suspend(rec["id"])
    return {"text": f"Agent \"{rec['name']}\" is suspended: its round is cut off, nothing starts it until agent_resume; messages for it wait on the bus."}


async def agent_resume(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_caroline(caller)):
        return e
    rec = _target(args)
    if rec is None:
        return _err(f"No agent {args.get('id')}.")
    akinakes_agents.resume(rec["id"])
    return {"text": f"Agent \"{rec['name']}\" goes on from where it was."}


async def agent_delete(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_caroline(caller)):
        return e
    rec = _target(args)
    if rec is None:
        return _err(f"No agent {args.get('id')}.")
    akinakes_agents.delete(rec["id"])
    return {"text": f"Deleted agent \"{rec['name']}\" with its memory, working folder, calendar and journal; its round is cut off and its claims released. What it already did in the world stays."}


async def stop_everything(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_caroline(caller)):
        return e
    killed = akinakes_agents.stop_everything()
    return {"text": f"Everything stopped: {killed['agents']} agent rounds and {killed['reminders']} reminder runs were cut off. Nothing starts until resume_everything. Nothing is deleted."}


async def resume_everything(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_caroline(caller)):
        return e
    akinakes_agents.resume_everything()
    return {"text": "Everything goes on from the points where it was stopped."}


# ---------------------------------------------------------------- the bus, for both

async def agent_send(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, tab = _caller()
    sender = akinakes_agents.uid_of(caller) if caller else agent_bus.tab_uid(tab)
    if not caller:
        agent_bus.register(sender)
    cancel = bool(args.get("cancel"))
    if cancel and caller:
        return _err("Only Caroline cancels an agent's work.")
    if cancel and not args.get("to"):
        return _err("A cancel goes to one agent: give to=.")
    try:
        sent = akinakes_agents.send(sender, args["text"], to=args.get("to"), domain=args.get("domain"), chain=args.get("chain"),
                                    kind=akinakes_agents.CANCEL_KIND if cancel else "message")
    except ValueError as exc:
        return _err(str(exc))
    who = sent["recipient"] or f"the first agent that takes the field {args.get('domain')}"
    if cancel:
        return {"text": f"Cancel sent to {who} (message {sent['id']}): the round it runs is cut off within {int(akinakes_agents.TICK_S)} s, and its next round reads why."}
    return {"text": f"Sent to {who} (message {sent['id']}, chain {sent['chain']})."}


# ---------------------------------------------------------------- the agent's own tools

async def agent_note(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    akinakes_agents.append_journal(caller, args["text"], args.get("step"))
    return {"text": "Written to your journal."}


async def agent_memory_save(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    try:
        fact = akinakes_agents.memory_save(caller, args["text"])
    except ValueError as exc:
        return _err(str(exc))
    return {"text": f"Remembered ({fact['id']})."}


async def agent_memory_recall(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    facts = akinakes_agents.memory_recall(caller, args.get("query") or "", int(args.get("limit") or 20))
    return {"text": "\n".join(f"- ({f['id']}, {f['at']}) {f['text']}" for f in facts) or "Nothing in your memory on that."}


async def agent_memory_forget(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    return {"text": "Forgotten." if akinakes_agents.memory_forget(caller, args["fact_id"]) else "No such fact."}


async def agent_calendar_add(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    try:
        event = akinakes_agents.add_calendar_event(caller, args["text"], args["at_iso"], _int(args.get("every_s")))
    except (ValueError, TypeError) as exc:
        return _err(str(exc))
    return {"text": f"In your calendar ({event['id']}): {event['atIso']}" + (f", every {event['everyS']} s" if event.get("everyS") else "") + ". It wakes you then."}


async def agent_calendar_list(_args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    rec = akinakes_agents.load(caller) or {}
    events = rec.get("calendar") or []
    return {"text": "\n".join(f"- {e['id']}: {e['atIso']}" + (f" every {e['everyS']} s" if e.get("everyS") else "") + f": {e['text']}" for e in events) or "Your calendar is empty."}


async def agent_calendar_remove(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    return {"text": "Removed." if akinakes_agents.remove_calendar_event(caller, args["event_id"]) else "No such event."}


async def agent_ask_owner(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    return {"text": akinakes_agents.ask_owner(caller, args["question"])}


async def agent_request_agent(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    return {"text": akinakes_agents.request_agent(caller, args["name"], args["purpose"], args.get("why") or "")}


async def agent_state_set(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    try:
        n = akinakes_agents.set_state(caller, args.get("text") or "")
    except ValueError as exc:
        return _err(str(exc))
    return {"text": f"Your task state is kept ({n} characters); your next round gets it whole."}


def _done_map(value: Any) -> dict[str, list[str]]:
    """[{"point": "p3", "files": [...]}, ...] or {"p3": [...]} -> {"p3": [...]}."""
    if isinstance(value, dict):
        return {str(k): [str(p) for p in (v if isinstance(v, list) else [v])] for k, v in value.items()}
    out: dict[str, list[str]] = {}
    for entry in value or []:
        if isinstance(entry, dict) and entry.get("point"):
            files = entry.get("files") or []
            out[str(entry["point"])] = [str(p) for p in (files if isinstance(files, list) else [files])]
    return out


async def agent_report_submit(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    caller, _tab = _caller()
    if (e := _only_agent(caller)):
        return e
    try:
        text = akinakes_agents.submit_report(caller, str(args.get("subject") or ""), str(args.get("version") or ""),
                                             [str(p) for p in args.get("files") or []], _done_map(args.get("done")),
                                             str(args.get("summary") or ""))
    except ValueError as exc:
        return _err(str(exc))
    return {"text": text}


def _review_target(args: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    caller, _tab = _caller()
    if (e := _only_caroline(caller)):
        return None, e
    rec = _target(args)
    if rec is None:
        return None, _err(f"No agent {args.get('agent') or args.get('id')}.")
    return rec, None


async def agent_review_verdict(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rec, e = _review_target(args)
    if e:
        return e
    reopen = args.get("reopen") or {}
    if isinstance(reopen, list):
        reopen = {str(r.get("point")): str(r.get("why") or "") for r in reopen if isinstance(r, dict) and r.get("point")}
    try:
        text = akinakes_agents.review_verdict(rec["id"], str(args.get("subject") or ""), str(args.get("version") or ""),
                                              str(args.get("decision") or ""), new_items=[str(t) for t in args.get("new_items") or []],
                                              reopen=reopen, note=str(args.get("note") or ""),
                                              reopen_reason=str(args.get("reopen_reason") or ""))
    except ValueError as exc:
        return _err(str(exc))
    return {"text": text}


async def agent_review_items(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rec, e = _review_target(args)
    if e:
        return e
    try:
        return {"text": akinakes_agents.review_add_items(rec["id"], str(args.get("subject") or ""), [str(t) for t in args.get("items") or []])}
    except ValueError as exc:
        return _err(str(exc))


async def agent_review_unstall(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rec, e = _review_target(args)
    if e:
        return e
    try:
        return {"text": akinakes_agents.review_unstall(rec["id"], str(args.get("subject") or ""), str(args.get("decision") or ""))}
    except ValueError as exc:
        return _err(str(exc))


async def agent_review_drop(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rec, e = _review_target(args)
    if e:
        return e
    try:
        return {"text": akinakes_agents.review_drop_item(rec["id"], str(args.get("subject") or ""), str(args.get("point") or ""),
                                                         str(args.get("why") or ""))}
    except ValueError as exc:
        return _err(str(exc))


async def agent_review_show(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    rec = _target(args)
    if rec is None:
        return _err(f"No agent {args.get('agent') or args.get('id')}.")
    from app import agent_reviews
    return {"text": agent_reviews.prompt_text(akinakes_agents.reviews_dir(rec["id"])) or "Nothing handed in for review."}


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


_S = {"type": "string"}
_LIST = {"type": "array", "items": {"type": "string"}}

# ---------------------------------------------------------------- claims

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
    "An Akinakes agent is a separate worker of Caroline's for a line of work that goes on by itself: a Ferret modeller, a "
    "Google Play publisher, the keeper of a Facebook channel, a representative in the correspondence with a given person "
    "or on a given theme, a coordinator of other agents on a theme. It has its own memory, calendar and working folder, "
    "all of Caroline's tools, and runs on Claude, SW or OpenAI. It has no dialogue with the owner: he sees its work on "
    "the Akinakes Agents page in Cat Tools. A one-off job is a task (task_start), a single later check is a reminder: no agent for those.",
    "Only you create agents: when the owner asks, or on your own when a line of work calls for one. An agent asks you over "
    "the bus when it needs another one.",
    "The owner's controls: agent_list and agent_show to look; agent_update to change purpose, description, conditions, "
    "model, the lowest and the highest model (min_model, max_model), "
    "interval, fields of work, owner's tab (and instruction= to give the agent an instruction that stands over its "
    "purpose); agent_suspend / agent_resume; agent_delete (everything of the agent goes: memory, folder, calendar, journal); "
    "agent_send to write to an agent over the bus (a running round gets it at once; cancel=true cuts the round off at once, "
    "for work that is not to go on); stop_everything (every agent and reminder cut off at once, nothing "
    "starts until resume_everything). When he says to stop everything, do it at once, without asking.",
    "Messages from agents reach your dialogue as \"[Agent bus]\" service messages. A confirmation or a decision only the "
    "owner can settle: put it to him, then send his answer back with agent_send, to the agent, with the same chain.",
    "Claims: several agents and you yourself may reach the same item (a mail, a chat message, a file, a task). Before you "
    "act on such an item, take it with claim_item (key like \"mail:<message-id>\"); if another holds it, leave it.",
    "Agents never send in the owner's name and never take a financial decision: the code stops both.",
    "The models of an agent are yours to choose, by how hard its work is, every time you create an agent AND every time you "
    "change its purpose, conditions or instruction (the owner, 2026-12-30: the product sets them, nobody tunes an agent by hand). "
    "min_model: its turns never run below it; max_model: never above it, not even when a turn is stuck (haiku < sonnet < opus; "
    "empty or \"any\": no bound). Routine, narrow work -- watching a page or a mailbox, sorting, reminders, short replies by "
    "a pattern: max_model haiku or sonnet, no min. Ordinary work with judgement -- correspondence on a theme, publishing by "
    "a known procedure, a channel: min sonnet or none, max sonnet or opus. Hard work -- modelling, code, design, research, "
    "negotiation, anything where a weak step costs much: min_model sonnet, max_model opus. Always set both and say why in "
    "one line; when an agent's work turns out harder or easier than you thought (it gets stuck, or its turns are simple), "
    "change them with agent_update. When you give none, the product chooses them by the theme of the agent's work.",
    "Reports of agents' work: an agent hands a finished version in with agent_report_submit; it reaches you as a [report]. "
    "Decide each version ONCE with agent_review_verdict (accept, or return with reopen= the points it showed done that are "
    "not and new_items= what else is wrong); later findings go in with agent_review_items, a point that no longer stands "
    "with agent_review_drop; agent_review_show lists the points. A version is never decided twice, and an acceptance is "
    "taken back only with reopen_reason naming the file of that version that shows what is wrong. A subject whose points "
    "went back open twice in a row is STOPPED: decide the approach (another method or tool, a point dropped, the work given "
    "up, a question to the owner) and send it with agent_review_unstall.",
))

PLUGIN = Plugin(
    name="akinakes_agents",
    description="Akinakes agents: create, change, suspend, resume, delete, write to them over the bus, stop everything; claims on items",
    usage_instructions=_USAGE,
    # Always at hand: "stop everything" must never wait on a search through the tool groups.
    always_loaded=True,
    tools=[
        PluginTool("agent_create",
                   "Create an Akinakes agent: name, purpose (what it is for), description, conditions of work, mode claude/sw/openai "
                   "(default claude), min_model and max_model (the lowest and the highest model its turns run on: haiku, sonnet or opus; "
                   "empty: no bound; choose both by how hard the work is), idle_s (idle "
                   "check interval, default 600), domains (its fields of work on the bus, comma-separated).",
                   {"name": str, "purpose": str, "description": str | None, "conditions": str | None, "mode": str | None,
                    "min_model": str | None, "max_model": str | None, "idle_s": int | None, "domains": str | None, "tab_id": str | None}, agent_create),
        PluginTool("agent_list", "Every Akinakes agent and every reminder: state, model, interval, fields, what each has spent.", {}, agent_list),
        PluginTool("agent_show", "One agent (id or name): settings, latest monologue, bus correspondence, end of its journal.", {"id": str}, agent_show),
        PluginTool("agent_update", "Change an agent (id or name): name, purpose, description, conditions, mode, min_model and max_model (haiku, "
                   "sonnet, opus, or \"any\"; set again by how hard the work is when you change what it does), idle_s, domains, tab_id; instruction= gives it an instruction that stands over its purpose "
                   "(a running round gets it at once).",
                   {"id": str, "name": str | None, "purpose": str | None, "description": str | None, "conditions": str | None,
                    "mode": str | None, "min_model": str | None, "max_model": str | None, "idle_s": int | None, "domains": str | None, "tab_id": str | None, "instruction": str | None}, agent_update),
        PluginTool("agent_suspend", "Suspend an agent: its round is cut off and nothing starts it until agent_resume.", {"id": str}, agent_suspend),
        PluginTool("agent_resume", "Let a suspended agent go on from where it was.", {"id": str}, agent_resume),
        PluginTool("agent_delete", "Delete an agent and everything of it: memory, working folder, calendar, journal (what it did stays).", {"id": str}, agent_delete),
        PluginTool("agent_send", "A message over the agent bus: to = an agent's id or name, \"owner\" (an agent writing to its own "
                   "Caroline tab; an agent writes to no other tab of the owner) or a bus uid; or domain = a field of work (the agent "
                   "that takes it gets it). chain = the chain of the message you answer. A round under way gets the message at once. "
                   "cancel=true (Caroline only, to one agent): the agent's round is cut off at once, its next round reads the text.",
                   {"text": str, "to": str | None, "domain": str | None, "chain": str | None, "cancel": bool | None}, agent_send),
        PluginTool("stop_everything", "Cut off every agent round and reminder run now; nothing starts until resume_everything. Nothing is deleted.", {}, stop_everything),
        PluginTool("resume_everything", "Let everything stopped go on from where it was.", {}, resume_everything),
        PluginTool("agent_note", "(agent) Write to your journal what you saw, did and what is pending; step= says where you are.", {"text": str, "step": str | None}, agent_note),
        PluginTool("agent_memory_save", "(agent) Remember a fact in your own memory.", {"text": str}, agent_memory_save),
        PluginTool("agent_memory_recall", "(agent) Look up facts in your own memory (by words of the query; empty query: the latest).", {"query": str | None, "limit": int | None}, agent_memory_recall),
        PluginTool("agent_memory_forget", "(agent) Forget one fact of your own memory.", {"fact_id": str}, agent_memory_forget),
        PluginTool("agent_calendar_add", "(agent) An event in your own calendar: it wakes you at at_iso; every_s repeats it.", {"text": str, "at_iso": str, "every_s": int | None}, agent_calendar_add),
        PluginTool("agent_calendar_list", "(agent) Your calendar.", {}, agent_calendar_list),
        PluginTool("agent_calendar_remove", "(agent) Remove an event of your calendar.", {"event_id": str}, agent_calendar_remove),
        PluginTool("agent_ask_owner", "(agent) A confirmation or decision only the owner can settle (any financial one first): over the bus to his tab, once; the answer comes back over the bus.", {"question": str}, agent_ask_owner),
        PluginTool("agent_request_agent", "(agent) Ask Caroline to create another agent (only she creates agents).", {"name": str, "purpose": str, "why": str | None}, agent_request_agent),
        PluginTool("agent_state_set", "(agent) Keep your task state, replaced whole: the task, what was decided, which file or script does "
                   "what, the current version, what is pending. Your next round gets it whole.", {"text": str}, agent_state_set),
        PluginTool("agent_report_submit",
                   "(agent) Hand in a finished version for Caroline's review: subject (what the work is), version, files (the pictures, "
                   "overlays and built files that show it; open them yourself first), done (for each open point you closed: "
                   "{point, files} with the files that show it closed; a point whose files did not change since your last version is "
                   "not taken), summary. Once per version.",
                   _schema({"subject": _S, "version": _S, "files": _LIST, "summary": _S,
                            "done": {"type": "array", "items": {"type": "object", "properties": {"point": _S, "files": _LIST},
                                                                "required": ["point", "files"]}}},
                           ["subject", "version", "files"]), agent_report_submit),
        PluginTool("agent_review_verdict",
                   "Decide an agent's handed-in version ONCE: decision accept or return; reopen = [{point, why}] for points it showed "
                   "done that are not; new_items = new points; note; reopen_reason (only to take an acceptance back: name the file "
                   "of that version that shows what is wrong).",
                   _schema({"agent": _S, "subject": _S, "version": _S, "decision": {"type": "string", "enum": ["accept", "return"]},
                            "new_items": _LIST, "note": _S, "reopen_reason": _S,
                            "reopen": {"type": "array", "items": {"type": "object", "properties": {"point": _S, "why": _S},
                                                                  "required": ["point"]}}},
                           ["agent", "subject", "version", "decision"]), agent_review_verdict),
        PluginTool("agent_review_items", "Later findings on an agent's work: new open points for its next version (the decided version keeps its decision).",
                   _schema({"agent": _S, "subject": _S, "items": _LIST}, ["agent", "subject", "items"]), agent_review_items),
        PluginTool("agent_review_drop", "Close a point of an agent's work that no longer stands (a wrong finding, a changed task), with why.",
                   _schema({"agent": _S, "subject": _S, "point": _S, "why": _S}, ["agent", "subject", "point", "why"]), agent_review_drop),
        PluginTool("agent_review_unstall", "Your decision on an agent's STOPPED subject (its points went back open twice in a row): how the work goes on.",
                   _schema({"agent": _S, "subject": _S, "decision": _S}, ["agent", "subject", "decision"]), agent_review_unstall),
        PluginTool("agent_review_show", "The work an agent handed in for review: per subject the last version, its state and the open points.",
                   _schema({"agent": _S}, ["agent"]), agent_review_show),
        PluginTool("claim_item", "Take an item (a mail, a chat message, a file, a task) before acting on it. Says whether it is yours or someone else's.", {"key": str, "note": str | None}, claim_item),
        PluginTool("release_item", "Give up an item you claimed.", {"key": str}, release_item),
        PluginTool("list_claims", "Every claim: who holds which item.", {}, list_claims),
    ],
)
