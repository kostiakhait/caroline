"""sw.action.check + sw.action.verify -- was a call that changes something done, when its answer never came?
(2026-12-23, explicit instruction, after a letter went out twice: the request timed out, was sent again on its own,
and both copies left.) A changing call is never repeated by itself (app/action_outcome.py); when it ends without
an answer, sw.action.check picks a read-only tool that would show the action's trace (a letter: the Sent folder of
the same mailbox; a message: the latest messages of that chat), the code calls it, and sw.action.verify reads that
result: done (do not repeat), not done (may be repeated), unclear (do not repeat until it is clear). The same check
runs before the main model repeats such a call.

Client-side only: run through the local microagent ladder."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

ACTION_CHECK = "sw.action.check"
ACTION_VERIFY = "sw.action.verify"

VERDICTS = ("done", "not_done", "unclear")

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_CHECK_PROMPT = (
    "An AI assistant called a tool that changes something in the user's world, and the call ended without an "
    "answer (the line broke or the time ran out), so nobody knows whether it was done. Choose ONE of the tools "
    "below that only read, whose result would show whether it was done: the trace the action leaves. A sent "
    "letter lies in the Sent folder of the same mailbox (the same recipients and subject, dated after the start); "
    "a posted message is among the latest messages of the same chat; a created, moved or deleted thing shows in "
    "its list. Give the arguments of that call: the same account, mailbox or chat as the action, and narrow it to "
    "the trace (subject, recipient, date) where the tool can. When none of the tools can show it, give an empty "
    "tool.\n\n"
    "ACTION: {tool}\n"
    "ITS ARGUMENTS: {args}\n"
    "STARTED AT: {started}\n\n"
    "TOOLS:\n{tools}\n\n"
    'Reply with a JSON object: {{"tool": "<tool name or empty>", "args": {{<arguments>}}, "why": "<one short sentence>"}}'
)

_VERIFY_PROMPT = (
    "An AI assistant called a tool that changes something in the user's world, and the call ended without an "
    "answer, so nobody knew whether it was done. Then it looked for the action's trace. Decide from what the "
    "check found:\n"
    '- "done": the trace is there (for a letter: one in Sent to the same recipients with the same subject, dated '
    "at or after the start; for a message: the same text in that chat after the start);\n"
    '- "not_done": the check looked where the trace would be, saw that time, and it is not there;\n'
    '- "unclear": the check failed, or did not cover the place or the time, or what it found does not settle it.\n'
    "{new_call}\n"
    "ACTION: {tool}\n"
    "ITS ARGUMENTS: {args}\n"
    "STARTED AT: {started}\n"
    "CHECK: {check_tool} {check_args}\n"
    "WHAT THE CHECK FOUND:\n{found}\n\n"
    'Reply with a JSON object: {{"verdict": "done" | "not_done" | "unclear", "same_action": true or false, '
    '"why": "<one short sentence>"}}'
)

_NEW_CALL = (
    "A NEW call is about to be made now: {new_tool} {new_args}. same_action is true when it would do the same "
    "thing again (the same letter or message to the same people, the same change), false when it is another action."
)
_NO_NEW_CALL = "There is no new call: same_action is true."


def prompt_check(input: Any, context: Any) -> str:
    return _CHECK_PROMPT.format(tool=input.get("tool") or "", args=input.get("args") or "{}",
                                started=input.get("started") or "", tools=input.get("tools") or "(none)")


def verify_check(input: Any, output: Any) -> Optional[str]:
    if not isinstance(output.get("tool"), str):
        return '"tool" must be a tool name, or empty'
    if output.get("tool") and not isinstance(output.get("args"), dict):
        return '"args" must be an object'
    if not str(output.get("why") or "").strip():
        return '"why" must say in one sentence why'
    return None


def prompt_verify(input: Any, context: Any) -> str:
    new_call = (_NEW_CALL.format(new_tool=input.get("tool") or "", new_args=input["new_args"])
                if input.get("new_args") else _NO_NEW_CALL)
    return _VERIFY_PROMPT.format(new_call=new_call, tool=input.get("tool") or "", args=input.get("args") or "{}",
                                 started=input.get("started") or "", check_tool=input.get("check_tool") or "",
                                 check_args=input.get("check_args") or "{}", found=input.get("found") or "(nothing)")


def verify_verdict(input: Any, output: Any) -> Optional[str]:
    if output.get("verdict") not in VERDICTS:
        return '"verdict" must be "done", "not_done" or "unclear"'
    if not isinstance(output.get("same_action"), bool):
        return '"same_action" must be true or false'
    if not str(output.get("why") or "").strip():
        return '"why" must say in one sentence why'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            ACTION_CHECK, "1",
            "Picks the read-only tool call that would show whether an action whose answer never came was done.",
            input_schema=_object({"tool": _STRING, "args": _STRING, "started": _STRING, "tools": _STRING}),
            output_schema=_object({"tool": _STRING, "args": {"type": "object"}, "why": _STRING}, required=["tool", "why"]),
            build_prompt=prompt_check, verify=verify_check,
        ),
        M.Agent(
            ACTION_VERIFY, "1",
            "Reads what a check found and says whether the action was done, not done, or unclear.",
            input_schema=_object({"tool": _STRING, "args": _STRING, "started": _STRING, "check_tool": _STRING,
                                  "check_args": _STRING, "found": _STRING, "new_args": _STRING},
                                 required=["tool", "args", "started", "check_tool", "found"]),
            output_schema=_object({"verdict": {"type": "string", "enum": list(VERDICTS)},
                                   "same_action": {"type": "boolean"}, "why": _STRING}),
            build_prompt=prompt_verify, verify=verify_verdict,
        ),
    ]
