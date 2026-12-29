"""Long waits never run in the foreground of a turn (2026-12-28, the owner: «Она должна такие циклы крутить в фоне, а
сообщения принимать»).

The CLI hands the owner's message to a running turn only between two tool calls. Live, tab 5: a Bash call polled the Mac
packaging log for up to ten minutes (a `for ... sleep 30` loop with timeout 590000), and his question waited all that time
in the CLI's queue. A shell call that asks for more than the CLI's own foreground limit (2 minutes, after which the CLI
moves a call without its own timeout to the background by itself) or loops on `sleep` is refused before it runs, with the
way to do it: the same command with run_in_background, whose end is reported to her; meanwhile the turn goes on.
"""

from __future__ import annotations

import re
from typing import Any

SHELL_TOOLS = ("Bash", "PowerShell")
FOREGROUND_LIMIT_MS = 120_000   # the CLI's own default foreground limit for a shell call

_LOOP = re.compile(r"\b(for|while|until|foreach)\b|\bdo\s*\{|ForEach-Object|\bwhile\s*\(", re.IGNORECASE)
_SLEEP = re.compile(r"\bsleep\b|Start-Sleep|\btimeout\s+/t\b", re.IGNORECASE)

REASON = (
    "Not run: a long wait in the foreground keeps the user's messages from you until it ends. Run the same command "
    "with run_in_background: true -- you are told when it finishes -- and go on with the turn meanwhile; never poll "
    "it with sleep in the foreground."
)


def refusal(tool_name: str, tool_input: dict[str, Any] | None) -> str | None:
    """The reason to refuse this call, or None to let it run."""
    if tool_name not in SHELL_TOOLS or not isinstance(tool_input, dict):
        return None
    if tool_input.get("run_in_background"):
        return None
    try:
        timeout = float(tool_input.get("timeout") or 0)
    except (TypeError, ValueError):
        timeout = 0.0
    command = str(tool_input.get("command") or "")
    if timeout > FOREGROUND_LIMIT_MS or (_LOOP.search(command) and _SLEEP.search(command)):
        return REASON
    return None


def pre_tool_use_output(hook_input: Any) -> dict[str, Any]:
    """The PreToolUse hook's answer: a deny with the reason, or nothing."""
    data = hook_input if isinstance(hook_input, dict) else {}
    tool_name = str(data.get("tool_name") or "")
    reason = refusal(tool_name, data.get("tool_input"))
    if reason is None:
        return {}
    from app.logging_setup import log_event

    log_event("engine", "foreground_wait_refused", tool=tool_name, session_id=str(data.get("session_id") or ""),
              command=str((data.get("tool_input") or {}).get("command") or "")[:200])
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


async def hook(hook_input: Any, tool_use_id: Any, context: Any) -> dict[str, Any]:
    """PreToolUse hook for the shell tools (engine_lifecycle.py's ClaudeAgentOptions)."""
    return pre_tool_use_output(hook_input)
