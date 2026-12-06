"""turn.track.route -- which track (matter) does the owner's new message belong to? (2026-11-20, owner's order after
three parallel matters -- a vacancy, an earlier confirmation to Anita, a letter to Anita -- were mixed in one reply.)

Judges only: the separate tasks the message holds (2026-12-01, owner: "В запросе пользователя может быть больше одной
задачи. Тогда их надо разделить и пустить разными ходами"), and for each the track it belongs to (an existing one, or a
new matter), which earlier messages of the owner are about the same matter, whether it is a plain mention or an explicit
instruction, and for a new matter the first importance estimate. The importance arithmetic is code
(app/track_importance.py); the block that goes to the engine and the separate turns are built in app/memory_advisor.py.

Client-side only: run through the local microagent ladder (same as sw.memory.need)."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

TRACK_ROUTE = "turn.track.route"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An AI secretary works on several matters of her owner in parallel. Each matter is a TRACK. Below are the open "
    "tracks (id, short description, importance 0..1, [closed] if finished), the track this tab worked on last, the "
    "owner's own earlier messages (numbered), the last lines of the conversation, and the owner's NEW message.\n\n"
    "1. Split the NEW message into its separate tasks. One message may hold several unrelated tasks (\"answer Anita and "
    "check the vacancy\"): each becomes its own PART, done as its own turn. The steps of ONE task (find the address, "
    "write the letter, send it, with copies) are one part, not several. Most messages are one part. A part's text is "
    "the owner's own words for that task, cut out of the message (the whole message when it is one part).\n"
    "2. For each part decide which track it belongs to. Read it in the light of the conversation: a short message such "
    "as \"check that the reply went out\" or \"yes\" belongs to the matter the conversation was just about, not to "
    "whichever track looks most like its words. A message about a vacancy is not about a mailbox check; a letter to "
    "a person is a track of that person's matter. A bare go-ahead (\"do it\", \"go on\", \"Делаем\") belongs to the "
    "matter of the OWNER'S OWN latest request that is not carried out yet (see his own messages below), or of the "
    "question the secretary just put to him in answer to him -- never to a report about an incoming letter or message "
    "that he did not react to.\n"
    "Lines of the conversation marked as a report on an incoming message, or as the secretary's own background work, "
    "are matters of their own and never part of the owner's request: a part belongs to such a matter only when it "
    "plainly speaks of that incoming message (its sender, its file, its content). A track whose description only names "
    "activities (\"checking mail\", \"gathering logs\", \"drafting a response\") without the person or thing it is "
    "about is not a matter: never put a request about a specific person or thing into it -- prefer a NEW matter.\n"
    "For each part give:\n"
    "- text: the owner's words of this part.\n"
    "- track_id: the id of the existing track it belongs to; \"\" when it starts a NEW matter that none of the tracks "
    "covers (or when it is small talk that belongs to no matter).\n"
    "- matter: 2 to 6 words naming the matter in the language of the message, as a person would say it (\"the "
    "vacancy at V2 Infra Tech\", \"the session with Anita\", \"the letter to Lynette Dickerson\"). Always give it.\n"
    "- earlier: the numbers of the owner's EARLIER messages (below) that are about this same matter -- the request it "
    "continues, the files he attached for it, his corrections and go-aheads; [] when none.\n"
    "- explicit: true when the owner gives an instruction or stresses importance about this matter (an order, \"do "
    "it\", \"this is important\", \"do not forget\", an angry correction of how it was handled); false for a plain "
    "mention or question.\n"
    "- importance: for a NEW matter only (track_id empty), how important it is for the owner, 0..1 (money, health, "
    "family, legal, deadlines today = high; routine = low); otherwise 0.\n\n"
    "OPEN TRACKS:\n{tracks}\n\nLAST WORKED ON IN THIS TAB: {current}\n\n"
    "THE OWNER'S OWN EARLIER MESSAGES (numbered, latest last):\n{owner_messages}\n\n"
    "CONVERSATION (latest last):\n{dialogue}\n\nNEW MESSAGE:\n{message}\n\n"
    'Reply with a JSON object: {{"parts": [{{"text": "...", "track_id": "<id or empty>", "matter": "...", '
    '"earlier": [], "explicit": true|false, "importance": 0.0}}]}}'
)


def prompt_track_route(input: Any, context: Any) -> str:
    tracks = input.get("tracks") or []
    lines = [
        f"- id: {t['id']} -- {t.get('description', '')}" + (f" -- importance {t['importance']:.2f}" if t.get("importance") is not None else "")
        + (" [closed]" if t.get("closed") else "")
        for t in tracks
    ]
    owner = [f"{i}. {text}" for i, text in enumerate(input.get("owner_messages") or [], 1)]
    return _PROMPT.format(
        tracks="\n".join(lines) or "(none)", current=input.get("current_id") or "(none)",
        dialogue="\n".join(input.get("dialogue") or []) or "(none)", message=input.get("message") or "(empty)",
        owner_messages="\n".join(owner) or "(none)",
    )


def parts_of(output: Any) -> list[dict[str, Any]]:
    """The parts of a verdict; a verdict of the earlier one-part shape is one part."""
    if not isinstance(output, dict):
        return []
    if isinstance(output.get("parts"), list):
        return [p for p in output["parts"] if isinstance(p, dict)]
    return [output] if "track_id" in output or "matter" in output else []


def verify_track_route(input: Any, output: Any) -> Optional[str]:
    ids = {t["id"] for t in input.get("tracks") or []}
    owner_count = len(input.get("owner_messages") or [])
    parts = parts_of(output)
    if not parts:
        return '"parts" must hold at least one part'
    for part in parts:
        track_id = part.get("track_id")
        if not isinstance(track_id, str) or (track_id and track_id not in ids):
            return '"track_id" must be "" or one of the given track ids'
        if not str(part.get("matter") or "").strip():
            return '"matter" must name the matter in a few words'
        if not isinstance(part.get("explicit"), bool):
            return '"explicit" must be true or false'
        importance = part.get("importance")
        if not isinstance(importance, (int, float)) or isinstance(importance, bool) or not 0 <= importance <= 1:
            return '"importance" must be a number from 0 to 1'
        earlier = part.get("earlier", [])
        if not isinstance(earlier, list) or any(
                not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= owner_count for n in earlier):
            return f'"earlier" must list numbers of the owner\'s earlier messages (1..{owner_count})'
    if len(parts) > 1 and any(not str(p.get("text") or "").strip() for p in parts):
        return 'each of several parts needs its "text"'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            TRACK_ROUTE, "3",
            "Splits the owner's new message into its separate tasks and decides for each which open track (matter) it "
            "belongs to, which earlier messages of the owner are about it, whether it is an explicit instruction, and "
            "rates a new matter's importance.",
            input_schema=_object(
                {"message": _STRING, "dialogue": {"type": "array", "items": _STRING},
                 "owner_messages": {"type": "array", "items": _STRING},
                 "tracks": {"type": "array", "items": {"type": "object"}}, "current_id": _STRING},
                required=["message"],
            ),
            output_schema=_object({"parts": {"type": "array", "items": _object({
                "text": _STRING, "track_id": _STRING, "matter": _STRING,
                "earlier": {"type": "array", "items": {"type": "integer"}},
                "explicit": {"type": "boolean"}, "importance": {"type": "number"}})}}),
            build_prompt=prompt_track_route, verify=verify_track_route,
        ),
    ]
