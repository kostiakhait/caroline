"""send.permission.covers -- whether one of the owner's soft permissions covers a send in his name (2026-12-02).

The owner gives a permission in his own words; it names a recipient, a channel, a topic, or any combination
(app/send_permissions.py). A send is covered when it fits EVERY part the permission names, read as the owner meant it
(a name and its nickname, "Telegram" and the Telegram account, a topic and a message plainly about it). Not covered
means the owner sees the final text first -- so in doubt the answer is "not covered". Not an evolvable role: run on
the local microagent ladder. Client-side only."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

COVERS = "send.permission.covers"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An assistant is about to send a message in its owner's name. The owner gave permissions in advance for some such "
    "sends to go without showing him the text first. Each permission names a recipient, a channel, a topic, or several "
    "of them; a part it does not name is not limited.\n"
    "The send is COVERED by a permission only when it fits EVERY part that permission names, read as the owner meant "
    "it: the same person under another form of the name, the same channel under another word, a message plainly about "
    "the topic. When in doubt, it is NOT covered -- then the owner simply sees the text first.\n\n"
    "PERMISSIONS:\n{permissions}\n\n"
    "THE SEND:\nchannel: {channel}\nrecipient: {recipient}\nsubject: {subject}\ntext: {text}\n\n"
    'Reply with JSON: {{"covered_by": "<the id of a permission that covers it>" or null}}'
)


def prompt_covers(input: Any, context: Any) -> str:
    lines = []
    for pid, p in (input.get("permissions") or {}).items():
        parts = [f"{k}: {p[k]}" for k in ("recipient", "channel", "topic") if p.get(k)]
        lines.append(f"- {pid}: " + "; ".join(parts) + f" (owner's words: \"{p.get('quote', '')}\")")
    send = input.get("send") or {}
    return _PROMPT.format(permissions="\n".join(lines) or "(none)", channel=send.get("channel", ""),
                          recipient=send.get("recipient", ""), subject=send.get("subject", ""), text=send.get("text", ""))


def verify_covers(input: Any, output: Any) -> Optional[str]:
    found = output.get("covered_by")
    if found is not None and found not in (input.get("permissions") or {}):
        return '"covered_by" must be null or one of the given permission ids'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            COVERS, "1", "Decides whether one of the owner's soft permissions covers a send in his name.",
            input_schema=_object({"permissions": {"type": "object"}, "send": {"type": "object"}}),
            output_schema=_object({"covered_by": {"type": ["string", "null"]}}),
            build_prompt=prompt_covers, verify=verify_covers,
        ),
    ]


async def covering_id(permissions: dict[str, Any], send: dict[str, str]) -> Optional[str]:
    """The id of the covering permission; None when none covers it or it could not be judged."""
    from app.logging_setup import log_event
    from app.plugins.voice_api import _run_local_microagent

    given = {"permissions": permissions, "send": send}
    try:
        result = await _run_local_microagent(COVERS, "app.microagents.send_permission", given)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "send_permission_judge_failed", error=f"{type(exc).__name__}: {exc}"[:200])
        return None
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict) or verify_covers(given, output):
        return None
    return output.get("covered_by")
