"""Recurring reminders against the user's standing rules (2026-11-30).

When rules are stored, every recurring reminder's text is compared with them. A contradiction goes to the user;
the text is changed only after their yes (the reminder is the user's own order)."""

from __future__ import annotations

from typing import Any

from app.logging_setup import log_event


def recurring_reminders() -> list[dict[str, str]]:
    from app.plugins.scheduler_plugin import _load_reminders

    return [{"id": r["id"], "note": r["note"]} for r in _load_reminders() if r.get("cron") and not r.get("fired") and r.get("note")]


async def _find(rules: list[str], reminders: list[dict[str, str]]) -> list[dict[str, Any]]:
    from app.microagents.reminder_rule_conflict import CONFLICT, verify_conflict
    from app.plugins.voice_api import _run_local_microagent

    agent_input = {"rules": rules, "reminders": reminders}
    result = await _run_local_microagent(CONFLICT, "app.microagents.reminder_rule_conflict", agent_input)
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict) or verify_conflict(agent_input, output):
        log_event("engine", "reminder_rule_check_failed", error=str((result or {}).get("error"))[:300])
        return []
    return output["conflicts"]


def note_for(conflicts: list[dict[str, Any]]) -> str:
    lines = [
        "[A standing rule of the user contradicts the text of a recurring reminder. Tell the user, quoting for each "
        "place the rule, the sentence of the reminder and what would stand there instead, and ask whether to change "
        "it. Change it with reminder_update only after they agree.]"
    ]
    for c in conflicts:
        lines.append(
            f"- reminder {c['reminder_id']}\n  rule: {c['rule']}\n  sentence now: {c['sentence']}\n"
            f"  instead: {c['replacement'] or '(delete it)'}"
        )
    return "\n".join(lines)


async def check(rules: list[str]) -> str:
    """The note to hand to the chat session, or "" when nothing contradicts. Never raises."""
    try:
        reminders = recurring_reminders()
        if not rules or not reminders:
            return ""
        conflicts = await _find(rules, reminders)
        if not conflicts:
            return ""
        log_event("engine", "reminder_rule_conflict", reminders=sorted({c["reminder_id"] for c in conflicts}))
        return note_for(conflicts)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "reminder_rule_check_failed", error=f"{type(exc).__name__}: {exc}"[:300])
        return ""
