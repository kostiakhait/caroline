"""A small, deliberate, source-agnostic short-term fact cache -- NOT a
transparent cache of any particular API's responses (that's notes_plugin.py's
own read-through cache, a separate and unrelated mechanism). Caroline decides
herself what goes in here (a credential, a contact, a command that worked, a
reference, an event, or anything else worth keeping handy for a while) via
owner_profile_plugin.py's sibling, working_memory_plugin.py -- this module is
only the storage/eviction/rendering layer.

Per explicit instruction (2026-10-04): frequently-needed facts don't only
come from Notes, and Notes may not exist at all for a given install (no SW
account) -- so this has to be its own mechanism, independent of Notes, not
folded into that read-cache. It's auto-injected into every system prompt
(same always-injected-but-must-stay-tiny shape as app/owner_profile.py), which
is why the prompt gets only a block assembled from the store, not the store.

Same local-JSON-in-workspace-dir pattern as persona.py/owner_profile.py.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

CATEGORIES = ("credentials", "contacts", "commands", "references", "events", "facts")

# Nothing stored here is ever evicted or cut (owner's order 2026-12-29). What goes into the system prompt is a block of at
# most BLOCK_CHARS characters that a microagent assembles from everything stored (memory.working_block, app/curated_block.py);
# 2000 is the owner's own figure for that block.
BLOCK_CHARS = 2000


@dataclass
class MemoryFact:
    key: str
    value: str
    created_at: float
    last_used_at: float
    use_count: int


def _working_memory_path(workspace_dir: str) -> Path:
    from app import tab_profile      # a tab with a profile of its own keeps its own copy

    return Path(tab_profile.state_dir(workspace_dir)) / "working_memory.json"


def _empty_store() -> dict[str, list[MemoryFact]]:
    return {c: [] for c in CATEGORIES}


def load_working_memory(workspace_dir: str) -> dict[str, list[MemoryFact]]:
    try:
        raw = json.loads(_working_memory_path(workspace_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return _empty_store()
    store = _empty_store()
    for category in CATEGORIES:
        for entry in raw.get(category) or []:
            try:
                store[category].append(MemoryFact(**entry))
            except TypeError:
                continue  # a malformed/old-shape entry -- drop rather than crash the whole load
    return store


def _save_working_memory(workspace_dir: str, store: dict[str, list[MemoryFact]]) -> None:
    raw = {category: [asdict(f) for f in facts] for category, facts in store.items()}
    _working_memory_path(workspace_dir).write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def remember_fact(workspace_dir: str, category: str, key: str, value: str) -> MemoryFact:
    if category not in CATEGORIES:
        raise ValueError(f'Unknown category "{category}" -- must be one of {", ".join(CATEGORIES)}.')
    store = load_working_memory(workspace_dir)
    now = time.time()
    existing = next((f for f in store[category] if f.key == key), None)
    if existing is not None:
        existing.value = value
        existing.last_used_at = now
        existing.use_count += 1
        fact = existing
    else:
        fact = MemoryFact(key=key, value=value, created_at=now, last_used_at=now, use_count=1)
        store[category].append(fact)
    _save_working_memory(workspace_dir, store)
    return fact


def touch_fact(workspace_dir: str, category: str, key: str) -> MemoryFact | None:
    """Marks a fact as genuinely reused again WITHOUT restating its value --
    see this module's own doc comment for why this, not a redundant
    remember_fact call, is what should drive the frequency signal."""
    if category not in CATEGORIES:
        raise ValueError(f'Unknown category "{category}" -- must be one of {", ".join(CATEGORIES)}.')
    store = load_working_memory(workspace_dir)
    fact = next((f for f in store[category] if f.key == key), None)
    if fact is None:
        return None
    fact.last_used_at = time.time()
    fact.use_count += 1
    _save_working_memory(workspace_dir, store)
    return fact


def forget_fact(workspace_dir: str, category: str, key: str) -> bool:
    if category not in CATEGORIES:
        raise ValueError(f'Unknown category "{category}" -- must be one of {", ".join(CATEGORIES)}.')
    store = load_working_memory(workspace_dir)
    facts = store[category]
    before = len(facts)
    store[category] = [f for f in facts if f.key != key]
    if len(store[category]) == before:
        return False
    _save_working_memory(workspace_dir, store)
    return True


def list_facts(workspace_dir: str, category: str | None = None) -> list[MemoryFact]:
    store = load_working_memory(workspace_dir)
    if category is not None:
        if category not in CATEGORIES:
            raise ValueError(f'Unknown category "{category}" -- must be one of {", ".join(CATEGORIES)}.')
        return list(store[category])
    return [f for cat in CATEGORIES for f in store[cat]]


def _facts_for_agent(store: dict[str, list[MemoryFact]]) -> list[dict]:
    return [{"category": c, "key": f.key, "value": f.value, "uses": f.use_count,
             "last_used": time.strftime("%Y-%m-%d", time.localtime(f.last_used_at))}
            for c in CATEGORIES for f in store[c]]


def _fallback_block(store: dict[str, list[MemoryFact]]) -> str:
    """Until a microagent has chosen: the most used and the latest facts, each whole, while they fit in BLOCK_CHARS. Nothing is
    deleted from the store by this."""
    facts = sorted(((c, f) for c in CATEGORIES for f in store[c]), key=lambda cf: (-cf[1].use_count, -cf[1].last_used_at))
    header = "Things you've chosen to keep handy (update via remember_fact, remove via forget_fact if stale):"
    lines, size = [], len(header)
    for category, fact in facts:
        line = f"[{category}] {fact.key}: {fact.value}"
        if size + 1 + len(line) <= BLOCK_CHARS:
            lines.append(line)
            size += 1 + len(line)
    return header + "\n" + "\n".join(lines) if lines else ""


async def choose_block(store: dict[str, list[MemoryFact]], request: str = "") -> str | None:
    """The microagent's block for this store (memory.working_block), or None when it could not be had."""
    from app.microagents.memory_working_block import WORKING_BLOCK
    from app.plugins.voice_api import _run_local_microagent

    result = await _run_local_microagent(WORKING_BLOCK, "app.microagents.memory_working_block",
                                         {"facts": _facts_for_agent(store), "budget": BLOCK_CHARS, "request": request})
    if (result or {}).get("status") != "ok":
        return None
    text = ((result or {}).get("output") or {}).get("text")
    return text if isinstance(text, str) else None


def working_memory_system_prompt_clause(store: dict[str, list[MemoryFact]], state_dir: str | None = None) -> str:
    """Always-on (called from chat_session.py's own system_prompt_parts, right next to owner_profile_system_prompt_clause).
    Returns "" when the store is empty. The block is the one a microagent chose from exactly this store, else the last one it
    chose, else the plain fallback; a new choice is started in the background whenever the store has changed."""
    if not any(store[c] for c in CATEGORIES):
        return ""
    if state_dir is None:
        return _fallback_block(store)
    from app import curated_block

    key = curated_block.fingerprint(_facts_for_agent(store))
    block, exact = curated_block.current(state_dir, "working_memory", key)
    if not exact:
        curated_block.refresh_in_background(state_dir, "working_memory", key, lambda: choose_block(store))
    return block if isinstance(block, str) and block else _fallback_block(store)
