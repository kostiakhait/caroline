"""What a tool's result looks like to the model (2026-12-18, the owner's order: tasks like a mail check must cost an order of
magnitude less, without Caroline losing anything she can do).

One rule for every tool, not a special case for any of them:
  - a finished operation's wrapper (operation_id, status) is dropped: the model gets the result itself;
  - JSON, also JSON inside a text result, is written compactly (no indentation);
  - in a list, an item a tool marked as needing no attention ("reportCode": "skip", or "attention": false) is not shown: the
    list says how many were left out and keeps their ids, so they can still be acted on (marked read, archived);
  - a long text repeated in many items of a list is written once, in a legend, and the items refer to it;
  - a result still longer than MAX_CHARS is cut, and the whole of it is put in a file of the workspace the model can read.
Whenever anything was left out, the original result is in that file: nothing is lost, it is just not sent every time.

Measured on a mail check (2026-12-18): one listing of ten mailboxes was 352 thousand characters, as the Python repr of the whole
envelope with an indented JSON inside; the model needed a few lines of it, and every later model call of the turn sent it again."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

MAX_CHARS = 16_000
REPEAT_MIN_LEN = 40
REPEAT_MIN_COUNT = 3
ID_KEYS = ("uid", "id", "message_id", "messageId", "key")
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")
# A call repeated with the same arguments gives its result again only when the result changed (2026-12-18: the same listing of
# ten mailboxes went into the context three times in one turn). The call itself is always made: a changed file, new mail, a
# reloaded page come through in full.
REPEAT_WINDOW_S = 900
_seen: dict[tuple[str, str], tuple[str, float]] = {}


def needs_no_attention(item: Any) -> bool:
    return isinstance(item, dict) and (item.get("attention") is False or item.get("reportCode") == "skip")


def _id_of(item: dict[str, Any]) -> Any:
    for key in ID_KEYS:
        if item.get(key) not in (None, ""):
            return item[key]
    return None


def _shrink_list(items: list[Any]) -> list[Any]:
    shown = [i for i in items if not needs_no_attention(i)]
    left = [i for i in items if needs_no_attention(i)]
    out: list[Any] = [_shrink(i) for i in shown]
    if left:
        ids = [x for x in (_id_of(i) for i in left) if x is not None]
        note: dict[str, Any] = {"not_shown": len(left), "why": "routine, needs no attention (mailings, notices)"}
        if ids:
            note["ids"] = ids
        out.append(note)
    # one legend for long texts repeated across the items
    counts: dict[tuple[str, str], int] = {}
    for item in out:
        if isinstance(item, dict):
            for key, value in item.items():
                if isinstance(value, str) and len(value) >= REPEAT_MIN_LEN:
                    counts[(key, value)] = counts.get((key, value), 0) + 1
    repeated = [kv for kv, n in counts.items() if n >= REPEAT_MIN_COUNT]
    if repeated:
        legend = {f"@{n + 1}": value for n, (_key, value) in enumerate(repeated)}
        ref = {kv: f"@{n + 1}" for n, kv in enumerate(repeated)}
        out = [{k: ref.get((k, v), v) if isinstance(v, str) else v for k, v in item.items()} if isinstance(item, dict) else item
               for item in out]
        out.insert(0, {"legend": legend})
    return out


def _shrink(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _shrink(v) for k, v in value.items()}
    if isinstance(value, list):
        return _shrink_list(value)
    return value


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _compact_text(text: str, shrink: bool = True) -> str:
    """A text with JSON in it (a tool's summary line, then the data): the JSON part written compactly (and shrunk)."""
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return text
    try:
        value, end = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return text
    return text[:start] + _compact_json(_shrink(value) if shrink else value) + text[start + end:]


def payload_of(envelope: dict[str, Any]) -> Any:
    """What the model needs of an operation's envelope: a finished one's result alone, anything else as it is."""
    if envelope.get("status") == "done" and "result" in envelope:
        result = envelope["result"]
        if isinstance(result, dict) and set(result) == {"text"} and isinstance(result["text"], str):
            return result["text"]
        return result
    return envelope


def _keep_whole(text: str, tool: str, workspace_dir: str | None) -> str | None:
    if not workspace_dir:
        return None
    try:
        folder = Path(workspace_dir) / "tool-outputs"
        folder.mkdir(parents=True, exist_ok=True)
        for old in sorted(folder.glob("*.txt"))[:-200]:   # the folder keeps the latest results only
            old.unlink(missing_ok=True)
        path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{_SAFE.sub('_', tool)[:40] or 'tool'}.txt"
        path.write_text(text, encoding="utf-8")
        return str(path)
    except OSError:
        return None


def render(envelope: Any, tool: str = "", workspace_dir: str | None = None, call_key: str | None = None,
           tab_id: str | None = None) -> str:
    """The text the model gets for a tool's result (see the module docstring). `call_key` (the tool and its whole arguments, of a
    finished call): when the same call gave this very text before in the tab, within REPEAT_WINDOW_S, a short line says so."""
    text = _render(envelope, tool, workspace_dir)
    if not call_key:
        return text
    now, key = time.time(), (tab_id or "", call_key)
    digest = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()
    for old in [k for k, (_d, at) in _seen.items() if now - at > REPEAT_WINDOW_S]:
        _seen.pop(old, None)
    before = _seen.get(key)
    _seen[key] = (digest, before[1] if before and before[0] == digest else now)
    if before and before[0] == digest and len(text) > 200:
        whole = _keep_whole(text, tool, workspace_dir)
        return (f"[This exact call gave the same result at {time.strftime('%H:%M', time.localtime(before[1]))} -- nothing has "
                "changed since; the result is above" + (f", and in {whole}]" if whole else "]"))
    return text


def _render(envelope: Any, tool: str, workspace_dir: str | None) -> str:
    payload = payload_of(envelope) if isinstance(envelope, dict) else envelope
    if isinstance(payload, str):
        plain, text = _compact_text(payload, shrink=False), _compact_text(payload)
        whole_text = payload
    else:
        plain, text = _compact_json(payload), _compact_json(_shrink(payload))
        whole_text = json.dumps(payload, ensure_ascii=False, indent=1, default=str)
    shrunk = text != plain
    too_long = len(text) > MAX_CHARS
    whole = _keep_whole(whole_text, tool, workspace_dir) if (shrunk or too_long) else None
    if too_long:
        text = text[:MAX_CHARS] + f"\n[cut at {MAX_CHARS} of {len(text)} characters"
        text += f"; the whole result is in {whole} -- read_file it in parts if more is needed]" if whole else "]"
    elif shrunk and whole:
        text += f"\n[routine items are left out of this view; the whole result is in {whole}]"
    return text
