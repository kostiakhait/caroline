"""The owner's standing instructions -- "always do X", "never do Y" -- kept locally and put into
EVERY system prompt (both engines), so a rule the owner gave once is in front of the model on every
turn, not found only when a memory search happens to surface it.

Why not save_info: that memory is a remote store read through a per-message search; a standing rule
that the search does not return in time is a rule the model never saw (seen live, 2026-10-26: she kept
volunteering findings the owner had not asked for).

No quantitative limit of any kind (owner's order 2026-12-29, after rules had been silently pushed out of a list of 30
entries / 3000 characters, and rule texts cut at 400 characters: "Все количественные ограничения должны быть
согласованы со мной"): nothing is evicted, nothing is cut, and any limit introduced later must be agreed with him.
Two tiers instead, so that the prompt stays short without losing a rule: a rule of priority ALWAYS_PRIORITY (4) or
more is in the prompt in full on every turn; a rule below that is kept in full too, but the prompt carries only a
reminder that such rules exist and on which topics, and the model asks for the full text with instruction_list(query)
when a topic comes up.

Priority is 1 (a preference) to 5 (a hard rule). use_count rises when the owner states the same instruction again
(saying it twice is a signal) and when the model reports having applied it (instruction_applied); it orders the
rules within a tier, it never removes one.

Local JSON in the workspace dir, same pattern as working_memory.py.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

MIN_PRIORITY = 1
MAX_PRIORITY = 5
DEFAULT_PRIORITY = 3
ALWAYS_PRIORITY = 4      # this priority and above: in the prompt in full on every turn; below: a reminder only
TOPIC_WORDS = 7          # the words of a low-priority rule that name its topic in the prompt's reminder


@dataclass
class Instruction:
    id: str
    text: str
    priority: int
    created_at: float
    last_used_at: float
    use_count: int


def _path(workspace_dir: str) -> Path:
    from app import tab_profile      # a tab with a profile of its own keeps its own standing instructions

    return Path(tab_profile.state_dir(workspace_dir)) / "instruction_memory.json"


def load_instructions(workspace_dir: str) -> list[Instruction]:
    try:
        raw = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    out: list[Instruction] = []
    for entry in raw if isinstance(raw, list) else []:
        try:
            out.append(Instruction(**entry))
        except TypeError:
            continue  # a malformed/old-shape entry -- drop rather than fail the whole load
    return out


def _save(workspace_dir: str, items: list[Instruction]) -> None:
    from app import state_sync

    path = _path(workspace_dir)
    shared = path == Path(workspace_dir) / "instruction_memory.json"   # a tab's own profile keeps its rules to itself
    before = state_sync.ids_in_file(workspace_dir, "rules") if shared else set()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(i) for i in items], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    if shared:
        # what this save dropped (forgotten, evicted) is deleted on the account's other machines too (app/state_sync.py)
        state_sync.removed(workspace_dir, "rules", before - {i.id for i in items})
        state_sync.changed(workspace_dir, "rules")


def _order(items: list[Instruction]) -> list[Instruction]:
    return sorted(items, key=lambda i: (-i.priority, -i.use_count, -i.last_used_at))


def _render_lines(items: list[Instruction]) -> list[str]:
    return [f"- [{i.priority}] ({i.id}) {i.text}" for i in _order(items)]


def topic_of(item: Instruction) -> str:
    words = item.text.split()
    return " ".join(words[:TOPIC_WORDS]) + (" ..." if len(words) > TOPIC_WORDS else "")


def render(items: list[Instruction]) -> str:
    if not items:
        return ""
    always = [i for i in items if i.priority >= ALWAYS_PRIORITY]
    rest = [i for i in items if i.priority < ALWAYS_PRIORITY]
    header = (
        "Standing instructions from your owner. They outrank your own judgement about what would be helpful, "
        "and apply on every turn until the owner changes them (the number is the priority, 5 = hard rule; "
        "the id is for instruction_forget/instruction_applied). Do not mention this list unless asked:"
    )
    parts = [header + "\n" + "\n".join(_render_lines(always))] if always else []
    if rest:
        topics = "\n".join(f"- ({i.id}) {topic_of(i)}" for i in _order(rest))
        parts.append(
            f"There are {len(rest)} more standing instructions of the owner, of lower priority, not shown in full here. "
            "They bind you just the same. When a matter below comes up in what you are about to do, call "
            "instruction_list with a word of the topic (or with nothing, for all of them), read them, and follow them. "
            "Topics:\n" + topics
        )
    return "\n\n".join(parts)


def find(items: list[Instruction], query: str) -> list[Instruction]:
    """The rules whose text holds every word of `query` (no query: all of them)."""
    words = [w for w in re.split(r"\W+", (query or "").casefold()) if w]
    return [i for i in _order(items) if all(w in i.text.casefold() for w in words)]


def _normalized(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def clamp_priority(value: object) -> int:
    try:
        return max(MIN_PRIORITY, min(MAX_PRIORITY, int(value)))  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return DEFAULT_PRIORITY


def add_instruction(workspace_dir: str, text: str, priority: object = None, same_as: str | None = None,
                    merged: bool = False) -> tuple[Instruction, list[Instruction], bool]:
    """Returns (the stored instruction, what it pushed out -- always [], nothing is ever pushed out --, whether it was
    already there). The
    same instruction stated again (same text up to case/punctuation) is not duplicated: its use_count
    rises and its priority becomes the higher of the two. `same_as`: the id of a stored one that says this in
    other words (judged by the caller); it counts as the same. `merged`: `text` is the one instruction that holds both
    (memory.formulate), and it replaces the stored wording."""
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("An instruction needs text.")
    prio = clamp_priority(priority) if priority is not None else None
    items = load_instructions(workspace_dir)
    now = time.time()
    key = _normalized(text)
    existing = next((i for i in items if i.id == same_as or _normalized(i.text) == key), None)
    if existing is not None:
        existing.use_count += 1
        existing.last_used_at = now
        if merged:
            existing.text = text
        if prio is not None:
            existing.priority = max(existing.priority, prio)
        item, repeated = existing, True
    else:
        item = Instruction(
            id=uuid.uuid4().hex[:6], text=text, priority=prio if prio is not None else DEFAULT_PRIORITY,
            created_at=now, last_used_at=now, use_count=1,
        )
        items.append(item)
        repeated = False
    _save(workspace_dir, items)
    return item, [], repeated


def mark_applied(workspace_dir: str, instruction_id: str) -> Instruction | None:
    items = load_instructions(workspace_dir)
    item = next((i for i in items if i.id == instruction_id), None)
    if item is None:
        return None
    item.use_count += 1
    item.last_used_at = time.time()
    _save(workspace_dir, items)
    return item


def forget_instruction(workspace_dir: str, instruction_id: str) -> bool:
    items = load_instructions(workspace_dir)
    kept = [i for i in items if i.id != instruction_id]
    if len(kept) == len(items):
        return False
    _save(workspace_dir, kept)
    from app import notification_policy

    notification_policy.forget_rule(workspace_dir, instruction_id)    # what the rule set about notifications
    return True


def instruction_memory_system_prompt_clause(workspace_dir: str) -> str:
    """Always-on, in both engines' system prompts. "" while nothing is stored."""
    return render(load_instructions(workspace_dir))
