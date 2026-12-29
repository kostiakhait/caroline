"""memory.topics_pick -- which topics of her topic memory go into the system prompt, chosen by a microagent (owner's order
2026-12-29: no fixed number of topics; the microagent decides how many, and sees the LRU and the LFU lists).

Client-side only: run through the local microagent ladder by app/memory_topics.py."""

from __future__ import annotations

import json
from typing import Any, List, Optional

from app.microagent_client import Microagent as M

TOPICS_PICK = "memory.topics_pick"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An assistant (Caroline) keeps a memory of tracks -- the topics she and her owner have been working on. All of them are "
    "stored and can be looked up; only some are listed, by short description, in her system prompt, so that she knows what is "
    "going on without asking. You choose which ones are listed, and how many.\n\n"
    "Every topic below has its description, whether it is open or closed, when it was last worked on, how many times it was "
    "worked on (episodes) and its importance (0-1, may be missing). Two orderings are given besides: the LRU list (topic ids, "
    "least recently worked on first) and the LFU list (topic ids, least often worked on first). Now: {now}. The track this tab "
    "is working on now: {current}.\n\n"
    "List: every topic worked on lately and still alive (open ones, or the ones the owner may come back to), the current track "
    "always, and older ones that are worked on again and again (high in the LFU list) or important -- those even when not touched "
    "for a long time. Leave out what is finished, old and was never returned to (the tail of both lists): she still finds "
    "those with request_info. Take as many as are really useful: neither a round number nor all of them for the sake of it.\n\n"
    "Topics (JSON):\n{topics}\n\nLRU list (oldest first):\n{lru}\n\nLFU list (rarest first):\n{lfu}\n\n"
    'Reply with a JSON object: {{"ids": ["<topic id>", ...] (the chosen ones, most useful first), "why": "<one line>"}}'
)


def prompt_topics_pick(input: Any, context: Any) -> str:
    dump = lambda value: json.dumps(value, ensure_ascii=False)
    return _PROMPT.format(now=input.get("now"), current=input.get("current_id") or "(none)", topics=dump(input.get("topics") or []),
                          lru=dump(input.get("lru") or []), lfu=dump(input.get("lfu") or []))


def verify_topics_pick(input: Any, output: Any) -> Optional[str]:
    ids = output.get("ids")
    known = {t.get("id") for t in input.get("topics") or []}
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return '"ids" must be a list of topic ids'
    if len(set(ids)) != len(ids):
        return '"ids" lists a topic twice'
    if any(i not in known for i in ids):
        return '"ids" holds an id that is not among the topics'
    current = input.get("current_id")
    if current in known and current not in ids:
        return "the current track must be listed"
    if known and not ids:
        return '"ids" must not be empty while topics exist'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            TOPICS_PICK, "1",
            "Chooses which topics of the topic memory are listed in the system prompt, and how many, from the LRU and LFU lists.",
            input_schema=_object({
                "topics": {"type": "array", "items": _object({
                    "id": _STRING, "description": _STRING, "status": _STRING, "last_episode_at": _STRING,
                    "episodes": {"type": "integer"}, "importance": {"type": "number"}}, required=["id", "description"])},
                "lru": {"type": "array", "items": _STRING}, "lfu": {"type": "array", "items": _STRING},
                "current_id": _STRING, "now": _STRING}, required=["topics", "lru", "lfu"]),
            output_schema=_object({"ids": {"type": "array", "items": _STRING}, "why": _STRING}, required=["ids"]),
            build_prompt=prompt_topics_pick, verify=verify_topics_pick,
        ),
    ]
