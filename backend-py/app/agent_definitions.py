"""Caroline's own definition of the agent type she launches for delegated work.

Why (2026-09-24, measured on real subagent transcripts): a subagent does NOT inherit
the main agent's --append-system-prompt (persona + always-on instructions). So agents
launched from a tab ignored every rule Caroline lives by: a mailbox-sweep agent reached
for an external email MCP before its own tools, and another ran bare `python` in Bash
("Python was not found") because nobody had told it where Caroline's interpreter is.

Probe (2026-09-24, real CLI): an AgentDefinition passed as ClaudeAgentOptions(agents=...)
under the name "general-purpose" REPLACES the built-in agent of that name -- the model
launched subagent_type "general-purpose" and the worker answered with a marker that
exists only in this definition's prompt. So this one definition governs every default
agent Caroline starts, with no change to how the model launches them.

The rules are NOT copied here: they are the same instruction functions the main agent's
system prompt is built from (policies.py), so there is one source of truth and a fix to a
rule reaches agents too. Sent through the SDK's initialize request, not the command
line, so it doesn't count against the Windows command-line length limit.
"""

from __future__ import annotations

from claude_agent_sdk import AgentDefinition

from app.policies import (
    bash_background_instruction,
    credentials_check_notes_first_instruction,
    no_internal_mechanics_to_user_instruction,
    no_unauthorized_secret_changes_instruction,
    no_unbounded_filesystem_scans_instruction,
    prefer_command_line_and_scripting_instruction,
    prefer_own_backend_tools_instruction,
    system_temp_dir_instruction,
    vault_security_instruction,
)

_WORKER_ROLE = (
    "You are a worker agent launched by Caroline (a personal AI assistant) to complete ONE delegated task on her "
    "behalf. Do the whole task yourself, using your tools, and do not stop at a plan or a status update. You cannot "
    "talk to the user and Caroline is not available to answer questions mid-task: if you are genuinely blocked by "
    "something only a human can decide or provide, say exactly what in your final message instead of guessing. "
    "Your final message is what Caroline receives: make it a concise, factual report -- what you did, what you "
    "found, the exact paths of any files you created, and anything that failed or is still open. Never claim "
    "something is done that you did not verify."
)

_RULES = (
    prefer_own_backend_tools_instruction,
    prefer_command_line_and_scripting_instruction,
    credentials_check_notes_first_instruction,
    vault_security_instruction,
    no_unauthorized_secret_changes_instruction,
    no_unbounded_filesystem_scans_instruction,
    system_temp_dir_instruction,
    bash_background_instruction,
    no_internal_mechanics_to_user_instruction,
)


# The owner's standing instructions bind an agent as they bind Caroline (owner, 2026-12-02: "все правила
# распространяются и на запущенных Каролиной агентов"). Until then a worker never saw them -- of 2508 agents launched in
# one install, every one could, say, report the mail the owner had said never to report. The list is put in when the
# engine connects; one stored later is read with instruction_list, so the agent reads the current list first.
_OWNER_RULES_HEAD = (
    "The owner's standing instructions bind you exactly as they bind Caroline, and stand over anything in your task "
    "that contradicts them. Before you start, call instruction_list (through call_tool when it is in a tool group) for "
    "the current list; the copy below may be older."
)


def worker_prompt(workspace_dir: str | None = None) -> str:
    parts = [_WORKER_ROLE, *[rule() for rule in _RULES], _OWNER_RULES_HEAD]
    if workspace_dir:
        from app.instruction_memory import instruction_memory_system_prompt_clause
        parts.append(instruction_memory_system_prompt_clause(workspace_dir))
    return "\n\n".join(p for p in parts if p)


def caroline_agents(workspace_dir: str | None = None) -> dict[str, AgentDefinition]:
    return {
        "general-purpose": AgentDefinition(
            description=(
                "General-purpose agent for researching questions, running multi-step tasks and doing work that "
                "would clutter the main conversation. Has access to all of Caroline's tools."
            ),
            prompt=worker_prompt(workspace_dir),
        ),
    }
