"""Reviews of an Akinakes agent's work (PLAN-AKINAKES-AGENTS 1ж).

An agent hands in a finished version of a piece of work (a subject: "a model", "a listing", "a report") with
agent_report_submit: the version, the files that show it, and the open points it says are done, each with the files that
show it done. Caroline decides it once with agent_review_verdict: accepted, or returned with the points that are still
wrong. Later findings on the same version are added to its list of points (agent_review_items); a second verdict on a
version is refused unless an accepted one is reopened with the file that shows what is wrong.

What the case of 30-31.12.2026 showed and this module stops:
- the same version was decided many times over in different chains (v1.2.20: eight returns, each with its own list), and
  versions were accepted and the acceptance taken back without a new picture;
- a point was reported done while the pictures had not changed (a step of the build had not run);
- the list of points lived only in bus messages, so a round that saw the last 12 000 characters of its journal worked on
  an old list;
- twenty versions in a row went back with the same points, and nothing stopped the work to change the approach.

So: the points are data (ids, state, the version they were opened in); a point is done only with a file that changed
since the agent's previous version of that subject; a point returned open twice in a row stops the subject until Caroline
decides how the work goes on (agent_review_unstall).

The reviews are kept in the agent's folder (reviews.json); they go with the agent when it is deleted."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

# A point returned open this many times in a row stops its subject (the owner's rule of 30.12.2026, rule 5: two versions in a
# row that do not move it).
STALL_RETURNS = 2
# How many versions of a subject are kept (the oldest go; the points stay).
VERSIONS_KEEP = 40
DECISIONS = ("accept", "return")

_lock = threading.RLock()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _key(subject: str) -> str:
    return " ".join((subject or "").lower().split())


def _path(agent_dir: Path) -> Path:
    return agent_dir / "reviews.json"


def load(agent_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads(_path(agent_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("subjects"), dict):
        data = {"subjects": {}}
    return data


def _save(agent_dir: Path, data: dict[str, Any]) -> None:
    path = _path(agent_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def file_digest(path: str) -> str | None:
    """sha256 of a file's bytes, None when it is not there."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _norm(path: str) -> str:
    return str(Path(str(path).strip().strip('"'))).replace("\\", "/")


def _subject(data: dict[str, Any], subject: str, create: bool = False) -> dict[str, Any] | None:
    key = _key(subject)
    if not key:
        raise ValueError("a review needs a subject (what the work is: the model, the page, the report)")
    sub = data["subjects"].get(key)
    if sub is None and create:
        sub = {"subject": subject.strip(), "items": [], "versions": [], "stalled": None, "accepted": None}
        data["subjects"][key] = sub
    return sub


def _item(sub: dict[str, Any], item_id: str) -> dict[str, Any] | None:
    return next((i for i in sub["items"] if i["id"] == str(item_id).strip()), None)


def _open_items(sub: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in sub["items"] if i["state"] == "open"]


def _last_version(sub: dict[str, Any]) -> dict[str, Any] | None:
    return sub["versions"][-1] if sub["versions"] else None


def _new_items(sub: dict[str, Any], texts: list[str], version: str | None, by: str) -> list[dict[str, Any]]:
    added = []
    for text in texts or []:
        text = str(text or "").strip()
        if not text:
            continue
        item = {"id": f"p{len(sub['items']) + 1}", "text": text[:2000], "state": "open", "openedIn": version, "openedIso": _now_iso(),
                "by": by, "returns": 0, "history": []}
        sub["items"].append(item)
        added.append(item)
    return added


# ---------------------------------------------------------------- the agent hands in a version

def submit(agent_dir: Path, subject: str, version: str, files: list[str], done: dict[str, list[str]] | None = None,
           summary: str = "", rung: str | None = None) -> dict[str, Any]:
    """A finished version for Caroline's review. Returns {"review": ..., "merged": bool, "refused": {item: why}}.

    Raises ValueError when the subject is stopped, when a file is missing, or when nothing is handed in. A point claimed done
    whose files did not change since the previous version is not taken as done: it is listed in "refused" with why."""
    version = str(version or "").strip()
    if not version:
        raise ValueError("a report needs the version it is about")
    files = [_norm(p) for p in files or [] if str(p or "").strip()]
    done = {str(k).strip(): [_norm(p) for p in (v or [])] for k, v in (done or {}).items() if str(k).strip()}
    for paths in done.values():
        files.extend(p for p in paths if p not in files)
    if not files:
        raise ValueError("a report needs the files that show the work (pictures, overlays, the built files)")
    missing = [p for p in files if file_digest(p) is None]
    if missing:
        raise ValueError("these files are not there: " + "; ".join(missing))
    with _lock:
        data = load(agent_dir)
        sub = _subject(data, subject, create=True)
        if sub["stalled"]:
            raise ValueError(
                f"\"{sub['subject']}\" is STOPPED since {sub['stalled']['atIso']}: points {', '.join(sub['stalled']['items'])} went back "
                "open twice in a row. Build no new version of it; Caroline decides how the work goes on (her answer comes over the bus).")
        last = _last_version(sub)
        merged = bool(last and last["status"] == "pending" and last["version"] == version)
        previous = next((v for v in reversed(sub["versions"]) if v["version"] != version), None)
        before = (previous or {}).get("files") or {}
        digests = {p: file_digest(p) for p in files}
        refused: dict[str, str] = {}
        claims: dict[str, list[str]] = {}
        for item_id, paths in done.items():
            item = _item(sub, item_id)
            if item is None:
                refused[item_id] = "no such point"
                continue
            if item["state"] != "open":
                refused[item_id] = f"the point is {item['state']}, not open"
                continue
            if not paths:
                refused[item_id] = "no file shows it done"
                continue
            changed = [p for p in paths if before.get(p) != digests.get(p)]
            if not changed:
                refused[item_id] = (f"its files are the same as in version {previous['version']}: nothing that shows it changed "
                                    "(rebuild what makes them, look at them, then report)")
                continue
            claims[item_id] = paths
        entry = {"version": version, "atIso": _now_iso(), "summary": (summary or "").strip()[:4000], "files": digests,
                 "claims": claims, "refused": refused, "rung": rung, "status": "pending", "verdict": None}
        if merged:
            last.update({k: entry[k] for k in ("atIso", "summary", "files", "rung")})
            last["claims"] = {**last.get("claims", {}), **claims}
            last["refused"] = refused
            entry = last
        else:
            if last and last["status"] == "pending":
                last["status"] = "superseded"
            sub["versions"].append(entry)
            sub["versions"] = sub["versions"][-VERSIONS_KEEP:]
        _save(agent_dir, data)
        return {"review": entry, "subject": sub["subject"], "merged": merged, "refused": refused}


# ---------------------------------------------------------------- Caroline decides

def verdict(agent_dir: Path, subject: str, version: str, decision: str, *, new_items: list[str] | None = None,
            reopen: dict[str, str] | None = None, note: str = "", reopen_reason: str = "", by: str = "caroline") -> dict[str, Any]:
    """The one decision on a version: "accept" or "return". On a return the points the agent showed done become done, except
    those in `reopen` ({id: what is still wrong}); `new_items` are new open points. A version already decided is refused,
    except an accepted one reopened with `reopen_reason` naming the file that shows what is wrong.

    Returns {"subject", "version", "decision", "open": [...], "stalled": [...] or None}."""
    decision = (decision or "").strip().lower()
    if decision not in DECISIONS:
        raise ValueError("the decision is accept or return")
    reopen = {str(k).strip(): str(v or "").strip() for k, v in (reopen or {}).items() if str(k).strip()}
    with _lock:
        data = load(agent_dir)
        sub = _subject(data, subject)
        if sub is None:
            raise ValueError(f"no work \"{subject}\" was handed in")
        ver = next((v for v in reversed(sub["versions"]) if v["version"] == str(version).strip()), None)
        if ver is None:
            raise ValueError(f"no version {version} of \"{sub['subject']}\" was handed in")
        if ver is not sub["versions"][-1]:
            raise ValueError(f"version {version} is not the latest of \"{sub['subject']}\" (that is {sub['versions'][-1]['version']}): "
                             "decide the latest one")
        if ver["status"] in ("accepted", "returned"):
            taking_back = ver["status"] == "accepted" and decision == "return"
            names_file = any(Path(p).name in reopen_reason or p in reopen_reason for p in ver["files"])
            if not (taking_back and names_file):
                raise ValueError(
                    f"version {version} of \"{sub['subject']}\" was already {ver['status']} at {ver['verdict']['atIso']}. One decision a "
                    "version: add later findings with agent_review_items; an acceptance is taken back only with reopen_reason naming "
                    "the file of this version that shows what is wrong.")
            sub["accepted"] = None
        claims = ver.get("claims") or {}
        unknown = [k for k in reopen if _item(sub, k) is None]
        if unknown:
            raise ValueError("no such points: " + ", ".join(unknown))
        if decision == "accept":
            for item in sub["items"]:
                if item["state"] == "open":
                    item["state"] = "done" if item["id"] in claims else "closed"
                    item["history"].append({"atIso": _now_iso(), "version": ver["version"], "state": item["state"]})
            ver["status"] = "accepted"
            sub["accepted"] = ver["version"]
        else:
            for item_id in claims:
                item = _item(sub, item_id)
                if item is not None and item_id not in reopen and item["state"] == "open":
                    item["state"] = "done"
                    item["returns"] = 0
                    item["history"].append({"atIso": _now_iso(), "version": ver["version"], "state": "done"})
            for item_id, why in reopen.items():
                item = _item(sub, item_id)
                if item["state"] != "open":
                    item["state"] = "open"
                    item["returns"] = 0
                item["history"].append({"atIso": _now_iso(), "version": ver["version"], "state": "reopened", "why": why[:1000]})
            # Every point that was open before this version and is still open after its return did not move.
            for item in _open_items(sub):
                if item.get("openedIn") != ver["version"]:
                    item["returns"] = int(item.get("returns") or 0) + 1
            _new_items(sub, new_items or [], ver["version"], by)
            ver["status"] = "returned"
            stuck = [i["id"] for i in _open_items(sub) if i["returns"] >= STALL_RETURNS]
            if stuck:
                sub["stalled"] = {"atIso": _now_iso(), "items": stuck, "version": ver["version"]}
        ver["verdict"] = {"atIso": _now_iso(), "by": by, "decision": decision, "note": (note or "").strip()[:4000],
                          "reopenReason": (reopen_reason or "").strip()[:1000] or None}
        _save(agent_dir, data)
        return {"subject": sub["subject"], "version": ver["version"], "decision": decision,
                "open": [dict(i) for i in _open_items(sub)], "stalled": (sub["stalled"] or {}).get("items")}


def add_items(agent_dir: Path, subject: str, texts: list[str], by: str = "caroline") -> list[dict[str, Any]]:
    """Later findings on a subject: new open points for the next version (a decided version keeps its decision)."""
    with _lock:
        data = load(agent_dir)
        sub = _subject(data, subject, create=True)
        last = _last_version(sub)
        added = _new_items(sub, texts, last["version"] if last else None, by)
        if not added:
            raise ValueError("no points given")
        _save(agent_dir, data)
        return added


def unstall(agent_dir: Path, subject: str, decision: str) -> dict[str, Any]:
    """Caroline's decision on a stopped subject (a new approach, a point dropped, the work given up): the subject goes on,
    its stuck points count from zero."""
    decision = (decision or "").strip()
    if not decision:
        raise ValueError("say how the work goes on")
    with _lock:
        data = load(agent_dir)
        sub = _subject(data, subject)
        if sub is None or not sub["stalled"]:
            raise ValueError(f"\"{subject}\" is not stopped")
        for item_id in sub["stalled"]["items"]:
            item = _item(sub, item_id)
            if item is not None:
                item["returns"] = 0
                item["history"].append({"atIso": _now_iso(), "state": "unstalled", "why": decision[:1000]})
        sub.setdefault("decisions", []).append({"atIso": _now_iso(), "text": decision[:2000], "stalled": sub["stalled"]})
        sub["stalled"] = None
        _save(agent_dir, data)
        return sub


def drop_item(agent_dir: Path, subject: str, item_id: str, why: str) -> dict[str, Any]:
    """Caroline closes a point that no longer stands (a wrong finding, a changed task)."""
    with _lock:
        data = load(agent_dir)
        sub = _subject(data, subject)
        item = _item(sub, item_id) if sub else None
        if item is None:
            raise ValueError(f"no point {item_id} in \"{subject}\"")
        item["state"] = "closed"
        item["history"].append({"atIso": _now_iso(), "state": "closed", "why": (why or "").strip()[:1000]})
        _save(agent_dir, data)
        return item


# ---------------------------------------------------------------- what the agent, Caroline and the ladder see

def review_rung(agent_dir: Path) -> str | None:
    """The model the agent's latest handed-in version of work not yet accepted was made on: its rounds on that work do not
    start below it (a returned version is not reworked by a weaker model than the one that made it)."""
    data = load(agent_dir)
    rungs = []
    for sub in data["subjects"].values():
        if sub.get("accepted") and (_last_version(sub) or {}).get("status") == "accepted":
            continue
        last = _last_version(sub)
        if last and last.get("rung"):
            rungs.append(last["rung"])
    return rungs and max(rungs, key=_rung_order) or None


def _rung_order(name: str) -> int:
    order = ("haiku", "sonnet", "opus")
    return order.index(name) if name in order else -1


def prompt_text(agent_dir: Path) -> str:
    """The agent's work under review, for its round: per subject the last version and its state, the open points with ids,
    and STOPPED when it is stopped. "" when nothing was handed in."""
    data = load(agent_dir)
    out = []
    for sub in data["subjects"].values():
        last = _last_version(sub)
        head = f"* {sub['subject']}: "
        if sub["stalled"]:
            head += (f"STOPPED since {sub['stalled']['atIso']} (points {', '.join(sub['stalled']['items'])} went back open twice in a row). "
                     "Build nothing more on it; send Caroline what you think blocks these points and wait for her decision.")
        elif last:
            head += f"version {last['version']} {last['status']}" + (f" ({last['verdict']['atIso']})" if last.get("verdict") else "")
        else:
            head += "nothing handed in yet"
        if sub.get("accepted") and last and last["status"] == "accepted":
            head += "; ACCEPTED"
        out.append(head)
        if last and last.get("verdict") and last["verdict"].get("note"):
            out.append(f"  Caroline: {last['verdict']['note'][:1500]}")
        for item in _open_items(sub):
            mark = f" (returned open {item['returns']}x)" if item.get("returns") else ""
            out.append(f"  - {item['id']}{mark}: {item['text']}")
        for d in (sub.get("decisions") or [])[-2:]:
            out.append(f"  Caroline's decision {d['atIso']}: {d['text'][:600]}")
    return "\n".join(out)


def unfinished(agent_dir: Path) -> bool:
    """Something the agent handed in is not accepted yet, or has open points."""
    for sub in load(agent_dir)["subjects"].values():
        last = _last_version(sub)
        if _open_items(sub) or (last is not None and last["status"] != "accepted"):
            return True
    return False


def summary_rows(agent_dir: Path) -> list[dict[str, Any]]:
    """For the card and agent_show: per subject its last version, state, open points and whether it is stopped."""
    data = load(agent_dir)
    rows = []
    for sub in data["subjects"].values():
        last = _last_version(sub) or {}
        rows.append({"subject": sub["subject"], "version": last.get("version"), "status": last.get("status"),
                     "open": len(_open_items(sub)), "stalled": bool(sub["stalled"]), "accepted": sub.get("accepted")})
    return rows


def new_chain() -> str:
    return uuid.uuid4().hex[:12]
