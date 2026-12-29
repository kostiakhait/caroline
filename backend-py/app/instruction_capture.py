"""Stores the lasting rules the user states, without depending on the model (2026-11-30).

capture() is run for every real user message; migrate() once per installation, over the dialogue logs kept so far.
The detection is turn.instruction.detect; the store is app/instruction_memory.py."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from app import dialogue_log, instruction_memory, notification_policy
from app.logging_setup import log_event

PRIORITY_OF_STRENGTH = {"normal": 3, "stressed": 4, "broken": 5}
MIGRATION_MARKER = "instruction_migration_done"
NOTIFY_CHECKED_FILE = "instruction_notify_checked.json"   # ids of stored rules whose notify decision has been made
MIGRATION_BATCH_CHARS = 8000
MIGRATION_MESSAGE_CHARS = 1500
MAX_CONTEXT_CHARS = 1500

_lock = asyncio.Lock()    # one detection at a time: each must see what the one before stored


async def _detect(message: str, context: str, stored: list[dict[str, str]]) -> list[dict[str, Any]] | None:
    """None when the microagent could not be run (as opposed to: no rule found)."""
    from app.microagents.instruction_detect import DETECT, verify_detect
    from app.plugins.voice_api import _run_local_microagent

    agent_input = {"message": message, "context": context[-MAX_CONTEXT_CHARS:], "stored": stored}
    try:
        result = await _run_local_microagent(DETECT, "app.microagents.instruction_detect", agent_input)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "instruction_detect_failed", error=f"{type(exc).__name__}: {exc}"[:300])
        return None
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict) or verify_detect(agent_input, output):
        log_event("engine", "instruction_detect_failed", error=str((result or {}).get("error"))[:300])
        return None
    return output["rules"]


async def _lasting(message: str, context: str, rule: str) -> bool:
    """The second opinion before a rule is written. No verdict: not written (a rule wrongly kept harms for months)."""
    from app.microagents.instruction_lasting import LASTING
    from app.plugins.voice_api import _run_local_microagent

    try:
        result = await _run_local_microagent(
            LASTING, "app.microagents.instruction_lasting",
            {"message": message, "context": context[-MAX_CONTEXT_CHARS:], "rule": rule},
        )
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "instruction_lasting_failed", error=f"{type(exc).__name__}: {exc}"[:300])
        return False
    output = (result or {}).get("output")
    if (result or {}).get("status") != "ok" or not isinstance(output, dict):
        log_event("engine", "instruction_lasting_failed", error=str((result or {}).get("error"))[:300])
        return False
    return output.get("verdict") == "lasting"


async def _confirmed(message: str, context: str, rules: list[dict[str, Any]], stored: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The rules less the new ones the second opinion rejects. A withdrawal and a repeat of a stored rule pass."""
    known = {s["id"] for s in stored}
    out = []
    for rule in rules:
        new = rule.get("applies", "future") == "future" and rule.get("same_as") not in known
        if not new or await _lasting(message, context, str(rule["text"])):
            out.append(rule)
        else:
            log_event("engine", "instruction_one_task_not_stored")
    return out


def tool_meanings(text: str) -> dict[str, str]:
    """Her own function names met in a rule or note, with what each does: memory.formulate says the action instead of
    the name ("email_feedback" -> mark the letters read and stop their reminders), and never guesses from the name."""
    import re

    from app.plugins.loader import discover_plugins

    words = set(re.findall(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+", text or ""))
    if not words:
        return {}
    try:
        tools = [tool for plugin in discover_plugins() for tool in plugin.tools]
    except Exception as exc:  # noqa: BLE001 -- without the list the text is formulated as it is
        log_event("engine", "tool_meanings_failed", error=f"{type(exc).__name__}: {exc}"[:300])
        return {}
    return {tool.name: " ".join(str(tool.description).split())[:400] for tool in tools if tool.name in words}


async def formulate(text: str, context: str, stored: list[dict[str, str]]) -> dict[str, Any]:
    """memory.formulate on one rule (owner's order 2026-12-27): {"text", "same_as", "merged"} to keep, or
    {"unclear": what is missing}. A failed run keeps the rule as it was caught."""
    from app.microagents.memory_formulate import FORMULATE
    from app.plugins.voice_api import _run_local_microagent

    agent_input = {"kind": "rule", "text": text, "context": context[-MAX_CONTEXT_CHARS:], "stored": stored,
                   "tools": tool_meanings(text)}
    try:
        result = await _run_local_microagent(FORMULATE, "app.microagents.memory_formulate", agent_input)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "instruction_formulate_failed", error=f"{type(exc).__name__}: {exc}"[:300])
        return {"text": text}
    output = (result or {}).get("output") or {}
    if (result or {}).get("status") != "ok":
        log_event("engine", "instruction_formulate_failed", error=str((result or {}).get("error"))[:300])
        return {"text": text}
    if output.get("status") == "unclear":
        log_event("engine", "instruction_unclear_not_stored", text=text[:300], missing=str(output.get("missing"))[:300])
        return {"unclear": str(output.get("missing") or "")}
    formulated = str(output.get("text") or "").strip() or text
    log_event("engine", "instruction_formulated", before=text[:300], after=formulated[:300], same_as=output.get("same_as"))
    if output.get("status") == "same":
        return {"text": formulated, "same_as": str(output.get("same_as")), "merged": True}
    return {"text": formulated}


async def _formulated(rules: list[dict[str, Any]], context: str, stored: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The new rules as clear instructions; a withdrawal or a plain repeat passes as it is, an unclear one is not kept."""
    out = []
    for rule in rules:
        if rule.get("applies", "future") != "future":
            out.append(rule)
            continue
        got = await formulate(str(rule["text"]), context, stored)
        if "unclear" in got:
            continue
        out.append({**rule, "text": got["text"], **({"same_as": got["same_as"], "merged": True} if got.get("merged") else {})})
    return out


def store(workspace_dir: str, rules: list[dict[str, Any]]) -> tuple[list[instruction_memory.Instruction], list[instruction_memory.Instruction]]:
    """(rules kept or raised, rules pushed out by them)."""
    kept: dict[str, instruction_memory.Instruction] = {}
    pushed_out: dict[str, instruction_memory.Instruction] = {}
    for rule in rules:
        if rule.get("applies", "future") != "future":
            continue
        priority = PRIORITY_OF_STRENGTH.get(str(rule.get("strength")), 3)
        item, evicted, _repeated = instruction_memory.add_instruction(
            workspace_dir, str(rule["text"]), priority, same_as=str(rule.get("same_as") or "") or None,
            merged=bool(rule.get("merged")),
        )
        kept[item.id] = item
        if "notify" in rule:
            _apply_notify(workspace_dir, item.id, rule.get("notify"))
        pushed_out.update({e.id: e for e in evicted})
    return [i for i in kept.values() if i.id not in pushed_out], list(pushed_out.values())


def _notify_checked(workspace_dir: str) -> set[str]:
    try:
        data = json.loads((Path(workspace_dir) / NOTIFY_CHECKED_FILE).read_text(encoding="utf-8"))
        return {str(x) for x in data} if isinstance(data, list) else set()
    except (OSError, ValueError):
        return set()


def _mark_notify_checked(workspace_dir: str, rule_id: str) -> None:
    checked = _notify_checked(workspace_dir) | {rule_id}
    try:
        (Path(workspace_dir) / NOTIFY_CHECKED_FILE).write_text(json.dumps(sorted(checked)), encoding="utf-8")
    except OSError as exc:
        log_event("engine", "instruction_notify_mark_failed", error=str(exc)[:200])


def _apply_notify(workspace_dir: str, rule_id: str, notify: Any) -> None:
    """The notification gate follows the rule (app/notification_policy.py), and the rule counts as decided."""
    if isinstance(notify, dict) and notify.get("mode") in notification_policy.MODES:
        notification_policy.set_entry(
            workspace_dir, notify["mode"], service=str(notify.get("service") or "").lower(),
            account=str(notify.get("account") or ""), chat=str(notify.get("chat") or ""), rule_id=rule_id,
        )
        log_event("engine", "instruction_notify_applied", rule_id=rule_id, mode=notify["mode"],
                  service=str(notify.get("service") or ""), account=str(notify.get("account") or ""))
    _mark_notify_checked(workspace_dir, rule_id)


async def reconcile_notify(workspace_dir: str) -> int:
    """Each stored rule that was never asked whether it is about being told of incoming messages is asked now, alone
    (2026-12-01: "Пожалуйста, никогда больше не пересказывай мне мой телеграм" was stored by the migration with no
    notify decision, so the gate kept passing every Telegram message on). Returns how many were decided; a rule the
    detector could not judge is tried again next time."""
    checked = _notify_checked(workspace_dir)
    decided = 0
    for item in instruction_memory.load_instructions(workspace_dir):
        if item.id in checked:
            continue
        async with _lock:
            rules = await _detect(item.text, "", [])
        if rules is None:
            continue
        notify = next((r.get("notify") for r in rules if isinstance(r.get("notify"), dict)), None)
        _apply_notify(workspace_dir, item.id, notify)
        decided += 1
    return decided


def _stored(workspace_dir: str) -> list[dict[str, str]]:
    return [{"id": i.id, "text": i.text} for i in instruction_memory.load_instructions(workspace_dir)]


def _last_reply(workspace_dir: str, tab_id: str) -> str:
    for entry in reversed(dialogue_log.read_entries(workspace_dir, tab_id)):
        if entry.get("role") == dialogue_log.ASSISTANT:
            return str(entry.get("text"))
    return ""


def withdraw(workspace_dir: str, rules: list[dict[str, Any]]) -> list[instruction_memory.Instruction]:
    """Forgets the stored rules the user took back; returns them."""
    ids = {str(r.get("same_as")) for r in rules if r.get("applies") == "withdrawn"}
    gone = [i for i in instruction_memory.load_instructions(workspace_dir) if i.id in ids]
    for item in gone:
        instruction_memory.forget_instruction(workspace_dir, item.id)
    return gone


async def capture(workspace_dir: str, tab_id: str, message: str) -> tuple[
        list[instruction_memory.Instruction], list[instruction_memory.Instruction], list[instruction_memory.Instruction]]:
    """Looks at one real user message and stores what it finds: (rules kept, rules pushed out, rules taken back).
    Never raises."""
    message = (message or "").strip()
    if not message:
        return [], [], []
    try:
        async with _lock:
            context = await asyncio.to_thread(_last_reply, workspace_dir, tab_id)
            stored = _stored(workspace_dir)
            rules = await _detect(message, context, stored)
            rules = await _confirmed(message, context, rules, stored) if rules else rules
            rules = await _formulated(rules, f"Owner: {message}\nCaroline before it: {context}", stored) if rules else rules
            if not rules:
                return [], [], []
            gone = withdraw(workspace_dir, rules)
            kept, pushed_out = store(workspace_dir, rules)
        if kept or pushed_out or gone:
            log_event("engine", "instruction_captured", tab_id=tab_id, kept=[i.id for i in kept],
                      pushed_out=len(pushed_out), withdrawn=[i.id for i in gone])
        return kept, pushed_out, gone
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "instruction_capture_failed", tab_id=tab_id, error=f"{type(exc).__name__}: {exc}"[:300])
        return [], [], []


def past_user_messages(workspace_dir: str) -> list[str]:
    """Every message the user typed, in every tab's log, oldest first."""
    entries: list[tuple[int, str]] = []
    for path in Path(workspace_dir).glob("dialogue-log-*.jsonl"):
        tab_id = path.stem[len("dialogue-log-"):]
        entries.extend(
            (int(e.get("ms") or 0), str(e["text"])[:MIGRATION_MESSAGE_CHARS])
            for e in dialogue_log.read_entries(workspace_dir, tab_id) if e.get("role") == dialogue_log.USER
        )
    return [text for _ms, text in sorted(entries)]


def _batches(messages: list[str]) -> list[str]:
    batches: list[str] = []
    current: list[str] = []
    size = 0
    for text in messages:
        if current and size + len(text) > MIGRATION_BATCH_CHARS:
            batches.append("\n---\n".join(current))
            current, size = [], 0
        current.append(text)
        size += len(text)
    if current:
        batches.append("\n---\n".join(current))
    return batches


def migration_pending(workspace_dir: str) -> bool:
    return not (Path(workspace_dir) / MIGRATION_MARKER).exists()


async def migrate(workspace_dir: str) -> list[instruction_memory.Instruction] | None:
    """Stores the rules given before they were being kept. Runs until it has succeeded once; None when it could
    not finish (it is tried again at the next start), else the stored rules that came from the past."""
    if not migration_pending(workspace_dir):
        return []
    found: dict[str, None] = {}
    messages = await asyncio.to_thread(past_user_messages, workspace_dir)
    for batch in _batches(messages):
        async with _lock:
            stored = _stored(workspace_dir)
            rules = await _detect(batch, "", stored)
            if rules is None:
                return None
            rules = await _confirmed(batch, "", rules, stored)
            kept, _pushed_out = store(workspace_dir, rules)
        found.update(dict.fromkeys(i.id for i in kept))
    (Path(workspace_dir) / MIGRATION_MARKER).write_text("done\n", encoding="utf-8")
    log_event("engine", "instruction_migration_done", messages=len(messages), rules=len(found))
    return [i for i in instruction_memory.load_instructions(workspace_dir) if i.id in found]
