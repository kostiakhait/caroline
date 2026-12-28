"""Recipes of earlier tasks, found at once (2026-12-18, the owner's order to make tasks like a mail check an order of magnitude
cheaper without making her less general).

The method memory (app/method_memory.py) already saves, after a turn with tool work, how the task was done, and the memory
advisor (app/memory_advisor.py) searches for it when the next request comes. But that search goes over the network and takes
20-28 seconds (and timed out in a measured run): by then the model had spent ten to fifteen calls finding out for itself which
tools to use and where the mailboxes are -- every call carrying the whole context.

So the saved methods are also kept here, on the machine, with the request they came from; a new request is matched against them
by its words (no network, no model), and a recipe that fits is glued to the message in the same instant. The remote search goes
on as before and adds what it finds. A hint, never a rule: the block says to use what fits and to ignore what does not."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from app.logging_setup import log_event

FILE = "method-recipes.json"
MAX_RECIPES = 200
MATCH_MIN = 0.5            # share of the words two requests have in common (Dice)
MAX_SHOWN = 2
METHOD_MAX_CHARS = 1500
STEM = 4
_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)
_STOP = frozenset(
    "the and for with that this from you your are was were has have not but all any can will please just now "
    "что это как для или при его она они мне мой моя мои про над под все всё вот так уже еще ещё надо нужно можно пожалуйста "
    "который которая которые чтобы если когда тоже тут там есть быть был была были".split()
)


def words(text: str) -> frozenset[str]:
    """The request's content words, cut to their stems (so that 'почту' and 'почта', 'check' and 'checks' meet)."""
    return frozenset(w[:STEM] for w in _WORD.findall((text or "").lower()) if w not in _STOP)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / FILE


def _load(workspace_dir: str) -> list[dict]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return [r for r in data if isinstance(r, dict) and r.get("request") and r.get("method")] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save(workspace_dir: str, recipes: list[dict]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(recipes[-MAX_RECIPES:], ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def add(workspace_dir: str, request: str, method: str) -> None:
    """Keeps a method with the request it came from. The same kind of request replaces its older recipe: the latest way wins."""
    request, method = (request or "").strip()[:600], (method or "").strip()[:METHOD_MAX_CHARS]
    if not words(request) or not method:
        return
    mine = words(request)
    kept = [r for r in _load(workspace_dir) if similarity(mine, words(r["request"])) < 0.8]
    kept.append({"request": request, "method": method, "at": int(time.time()), "uses": 0})
    _save(workspace_dir, kept)


def find(workspace_dir: str, request: str) -> list[dict]:
    mine = words(request)
    scored = sorted(((similarity(mine, words(r["request"])), r) for r in _load(workspace_dir)), key=lambda x: -x[0])
    return [r for score, r in scored if score >= MATCH_MIN][:MAX_SHOWN]


def block(workspace_dir: str, request: str) -> str:
    """The text glued to a request: how tasks like it were done before. "" when nothing fits."""
    found = find(workspace_dir, request)
    if not found:
        return ""
    recipes = _load(workspace_dir)
    for hit in found:
        for r in recipes:
            if r["request"] == hit["request"]:
                r["uses"] = int(r.get("uses") or 0) + 1
    try:
        _save(workspace_dir, recipes)
    except OSError:
        pass
    log_event("engine", "recipes_found", count=len(found))
    lines = "\n".join(f"- {r['method']}" for r in found)
    return (
        "[From your own memory of earlier tasks like this one (found at once, on this machine). If it fits what is asked now, "
        "start from it instead of finding the way out again; if it does not fit, ignore it.]\n" + lines
    )
