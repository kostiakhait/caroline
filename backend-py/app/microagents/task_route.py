"""task.route -- what the owner's new message is to the tasks of this tab (the owner, 2027-01-01: «Если вкладка решает
несколько задач, каждая из них должна идти своим исполнителем»): talk the dialogue answers itself, a new task (and who does
it: one of the Akinakes agents whose line of work it is, or a worker of its own), or a word on a task already given.

Judges only; app/task_router.py does what it says. Client-side only: run through the local microagent ladder."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

TASK_ROUTE = "task.route"
ACTIONS = ("talk", "new", "clarify", "cancel", "progress", "manage", "unclear")
ON_A_TASK = ("clarify", "cancel", "progress")

_STRING = {"type": "string"}

_PROMPT = (
    "An AI secretary talks with her owner. She does not do the work in the conversation itself: every task goes to a worker "
    "of its own, and she only hands it out, passes the owner's words on and reports. Decide what the owner's NEW message is.\n\n"
    "action:\n"
    "- talk: the secretary answers it herself, in this conversation, at once: a question she can answer from what she knows or "
    "with one or two quick look-ups, small talk, thinking aloud, a fact or rule to remember, setting one reminder or calendar "
    "entry, a yes or no to something SHE asked that is not one of the open tasks below.\n"
    "- new: work to be done that none of the open tasks covers: it needs several steps, tools, files, pages, letters, "
    "code, models, research, or time.\n"
    "- clarify: it adds to, corrects, answers a question of, or gives a go-ahead for one of the OPEN TASKS (task_id). An "
    "objection to a result just reported is a clarify of that task while it is open; when the task is among the CLOSED ones, "
    "it is new work (action new), with the closed task's id in task_id.\n"
    "- cancel: the owner no longer wants one open task done, or wants it stopped (task_id).\n"
    "  For clarify, cancel and progress task_id is \"*\" when he means all the open tasks at once (\"go on\" after everything was "
    "stopped, \"cancel it all\").\n"
    "- progress: he asks how an open task is going, or where its result is (task_id).\n"
    "- manage: he speaks about the workers and agents themselves, not about work: create, change, suspend, delete an agent, "
    "stop everything, change the mode or the order of tasks.\n"
    "- unclear: it is plainly about the work, but it fits two or more open tasks equally and a wrong guess would spoil work. "
    "Rare: the conversation's last lines almost always settle it. Never for a message that can be a task of its own.\n\n"
    "A short message (\"yes\", \"go on\", \"do it\", \"Делай\") answers what the secretary said last: find in the conversation "
    "which task that was; a task that waits for the owner's answer comes first.\n\n"
    "For a NEW task also give:\n"
    "- agent_id: the id of the agent below whose PURPOSE this work belongs to, when there is one. The purpose must cover "
    "the work, not merely touch its subject; otherwise \"\" (a worker is made for this task). An agent that is suspended is still "
    "named when the work is its.\n"
    "- title: 2 to 8 words naming the task, in the language of the message.\n"
    "- criteria: one to three sentences, in the language of the message: what must be true for the task to be finished, "
    "taken only from what the owner asked; invent no wish he did not state.\n"
    "- urgent: true only when he says it is urgent, or the time he names is today.\n"
    "- after: the id of an open task whose result this one needs before it can start, else \"\".\n\n"
    "OPEN TASKS:\n{open}\n\nCLOSED TASKS (latest):\n{closed}\n\nAGENTS:\n{agents}\n\n"
    "WHAT THE MESSAGE IS ABOUT (the matter, by another judge): {matter}\n\n"
    "CONVERSATION (latest last):\n{dialogue}\n\nNEW MESSAGE:\n{message}\n\n"
    'Reply with a JSON object: {{"action": "...", "task_id": "<id or empty>", "agent_id": "<id or empty>", "title": "...", '
    '"criteria": "...", "urgent": false, "after": "", "why": "<one short sentence>"}}'
)


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


def _tasks(rows: list[dict[str, Any]]) -> str:
    return "\n".join(f"- id: {t['id']} -- {t.get('text', '')}" for t in rows) or "(none)"


def prompt_task_route(input: Any, context: Any) -> str:
    agents = "\n".join(
        f"- id: {a['id']} -- \"{a.get('name', '')}\"; purpose: {a.get('purpose', '')}"
        + (f"; conditions: {a['conditions']}" if a.get("conditions") else "") + f"; {a.get('state', '')}"
        for a in input.get("agents") or []) or "(none)"
    return _PROMPT.format(
        open=_tasks(input.get("open") or []), closed=_tasks(input.get("closed") or []), agents=agents,
        matter=input.get("matter") or "(not known)", dialogue="\n".join(input.get("dialogue") or []) or "(none)",
        message=input.get("message") or "(empty)")


def verify_task_route(input: Any, output: Any) -> Optional[str]:
    action = output.get("action")
    if action not in ACTIONS:
        return f'"action" must be one of {", ".join(ACTIONS)}'
    open_ids = {t["id"] for t in input.get("open") or []}
    known = open_ids | {t["id"] for t in input.get("closed") or []}
    task_id = output.get("task_id") or ""
    if task_id == "*" and action in ON_A_TASK:
        return None if open_ids else f'there is no open task to "{action}"'
    if action in ("clarify", "cancel") and task_id not in open_ids:
        return f'"{action}" needs the "task_id" of an OPEN task'
    if task_id and task_id not in known:
        return '"task_id" must be "" or one of the given task ids'
    if action != "new":
        return None
    if (output.get("agent_id") or "") not in {"", *(a["id"] for a in input.get("agents") or [])}:
        return '"agent_id" must be "" or one of the given agent ids'
    if (output.get("after") or "") not in {"", *open_ids}:
        return '"after" must be "" or the id of an open task'
    if not str(output.get("title") or "").strip():
        return 'a new task needs a "title"'
    if not str(output.get("criteria") or "").strip():
        return 'a new task needs its "criteria"'
    return None


def llm_agents() -> List["M.Agent"]:
    rows = {"type": "array", "items": {"type": "object"}}
    return [
        M.Agent(
            TASK_ROUTE, "1",
            "Decides what the owner's new message is to the tasks under way: talk, a new task and who does it, or a word on one of them.",
            input_schema=_object({"message": _STRING, "dialogue": {"type": "array", "items": _STRING}, "matter": _STRING,
                                  "open": rows, "closed": rows, "agents": rows}, required=["message"]),
            output_schema=_object({"action": _STRING, "task_id": _STRING, "agent_id": _STRING, "title": _STRING,
                                   "criteria": _STRING, "urgent": {"type": "boolean"}, "after": _STRING, "why": _STRING},
                                  required=["action"]),
            build_prompt=prompt_task_route, verify=verify_task_route,
        ),
    ]
