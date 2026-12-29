"""Recipes of earlier tasks, found at once (2026-12-18, the owner's order to make tasks like a mail check an order of magnitude
cheaper without making her less general).

The method memory (app/method_memory.py) already saves, after a turn with tool work, how the task was done, and the memory
advisor (app/memory_advisor.py) searches for it when the next request comes. But that search goes over the network and takes
20-28 seconds (and timed out in a measured run): by then the model had spent ten to fifteen calls finding out for itself which
tools to use and where the mailboxes are -- every call carrying the whole context.

So the saved methods are also kept here, on the machine, with the request they came from; a new request is matched against them
by its words (no network, no model), and a recipe that fits is glued to the message in the same instant. The remote search
goes on as before and adds what it finds. A hint, never a rule: the block says to use what fits and to ignore what does not.

Two levels, and nothing is dropped or cut (owner's order 2026-12-29: a cap of 200 recipes and 1500 characters of a method "does
not do"):
* by how many: the recipes added or used lately are in the hot file, searched at once; the ones not touched for HOT_DAYS move to
  the archive file, which is searched when the hot file has nothing that fits. A recipe found there is used and is hot again.
* by how long: a recipe is kept whole; the message gets its digest -- the whole method when it is short, else its beginning up to
  the last paragraph or sentence that fits -- with the recipe's id, and recipe_get(id) (plugins/recipes_plugin.py) gives the rest.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from app.logging_setup import log_event

FILE = "method-recipes.json"
ARCHIVE_FILE = "method-recipes-archive.json"
HOT_DAYS = 60              # not touched for this long: moved to the archive file (searched all the same, nothing is deleted)
DIGEST_CHARS = 600         # what of a long method is shown in the message; the whole of it is at recipe_get
MATCH_MIN = 0.5            # share of the words two requests have in common (Dice)
MAX_SHOWN = 2
STEM = 4
_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)
_SENTENCE_END = re.compile(r"[.!?。](?=\s)|\n")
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


def digest(method: str, size: int = DIGEST_CHARS) -> str:
    """The method itself when it fits `size`, else its beginning up to the last paragraph or sentence end that fits (a word at
    worst), never cut inside a sentence while a sentence end exists."""
    if len(method) <= size:
        return method
    head = method[:size]
    cut = head.rfind("\n\n")
    if cut < size // 3:
        ends = [m.end() for m in _SENTENCE_END.finditer(head)]
        cut = ends[-1] if ends else -1
    if cut < size // 3:
        cut = head.rfind(" ")
    return head[:cut if cut > 0 else size].rstrip() + " [...]"


def _rid(request: str, at: int) -> str:
    return hashlib.sha1(f"{at}|{request}".encode("utf-8")).hexdigest()[:8]


def _path(workspace_dir: str, name: str = FILE) -> Path:
    return Path(workspace_dir) / name


def _load(workspace_dir: str, name: str = FILE) -> list[dict]:
    try:
        data = json.loads(_path(workspace_dir, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    recipes = [r for r in data if isinstance(r, dict) and r.get("request") and r.get("method")] if isinstance(data, list) else []
    for r in recipes:       # a record of the older shape gets what the new one has
        r.setdefault("at", 0)
        r.setdefault("id", _rid(r["request"], r["at"]))
        r.setdefault("used_at", r["at"])
        r.setdefault("uses", 0)
    return recipes


def _write(workspace_dir: str, name: str, recipes: list[dict]) -> None:
    path = _path(workspace_dir, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(recipes, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _save(workspace_dir: str, hot: list[dict], archive: list[dict], now: float | None = None) -> None:
    """Writes both levels; what was not touched for HOT_DAYS goes to the archive file, what was used there comes back."""
    border = (now if now is not None else time.time()) - HOT_DAYS * 86400
    everything = hot + archive
    new_hot = [r for r in everything if max(r["at"], r["used_at"]) >= border]
    new_archive = [r for r in everything if max(r["at"], r["used_at"]) < border]
    _write(workspace_dir, FILE, new_hot)
    _write(workspace_dir, ARCHIVE_FILE, new_archive)


def add(workspace_dir: str, request: str, method: str) -> None:
    """Keeps a method with the request it came from. The same kind of request replaces its older recipe: the latest way wins."""
    request, method = (request or "").strip(), (method or "").strip()
    if not words(request) or not method:
        return
    mine = words(request)
    now = int(time.time())
    hot = [r for r in _load(workspace_dir) if similarity(mine, words(r["request"])) < 0.8]
    archive = [r for r in _load(workspace_dir, ARCHIVE_FILE) if similarity(mine, words(r["request"])) < 0.8]
    hot.append({"id": _rid(request, now), "request": request, "method": method, "at": now, "used_at": now, "uses": 0})
    _save(workspace_dir, hot, archive)


def _best(recipes: list[dict], request: str) -> list[dict]:
    mine = words(request)
    scored = sorted(((similarity(mine, words(r["request"])), r) for r in recipes), key=lambda x: -x[0])
    return [r for score, r in scored if score >= MATCH_MIN][:MAX_SHOWN]


def find(workspace_dir: str, request: str) -> list[dict]:
    """The recipes that fit the request: from the hot file, and from the archive only when the hot one has none."""
    return _best(_load(workspace_dir), request) or _best(_load(workspace_dir, ARCHIVE_FILE), request)


def get(workspace_dir: str, recipe_id: str) -> dict | None:
    """One recipe whole, from either level."""
    return next((r for r in _load(workspace_dir) + _load(workspace_dir, ARCHIVE_FILE) if r["id"] == recipe_id), None)


def block(workspace_dir: str, request: str) -> str:
    """The text glued to a request: how tasks like it were done before. "" when nothing fits."""
    found = find(workspace_dir, request)
    if not found:
        return ""
    ids = {r["id"] for r in found}
    now = int(time.time())
    hot, archive = _load(workspace_dir), _load(workspace_dir, ARCHIVE_FILE)
    for r in hot + archive:
        if r["id"] in ids:
            r["uses"] = int(r.get("uses") or 0) + 1
            r["used_at"] = now
    try:
        _save(workspace_dir, hot, archive)
    except OSError:
        pass
    log_event("engine", "recipes_found", count=len(found))
    lines = []
    for r in found:
        short = digest(r["method"])
        lines.append(f"- {short}" + (f"  (recipe {r['id']} goes on: call recipe_get with this id for all of it)" if short != r["method"] else ""))
    return (
        "[From your own memory of earlier tasks like this one (found at once, on this machine). If it fits what is asked now, "
        "start from it instead of finding the way out again; if it does not fit, ignore it.]\n" + "\n".join(lines)
    )
