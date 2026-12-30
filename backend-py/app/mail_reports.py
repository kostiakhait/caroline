"""What Caroline has told the owner about each letter, kept by code (2026-11-30).

The unread flag used to decide what is reported: mail read anywhere else (on the phone, by the owner) was never
reported, and what she had reported stayed unread and was reported again. The flag says nothing about that. Now:

  * an IMPORTANT letter (judged by app/microagents/mail_importance.py, with the owner's own rules) is reported in EVERY
    report until the owner reacts to it, with the words that Caroline considers it important and is waiting for the
    owner's reaction; it is never marked read before that (owner's order 2026-12-02: a visa centre's request for
    documents with a three-day deadline was reported once and marked read -- the old rule stopped reminding after a
    day, allowed one reminder per 120 minutes so a two-hourly report that came a minute early skipped it, and the old
    importance definition demanded that a person wrote the letter);
  * any other letter (a mailing, a promotion, a routine notice) is not reported at all and is marked read (owner,
    2026-12-02: mailing-list junk was reported for no reason).

An important letter that has dropped out of the listed window is still brought back: email_list_messages adds every
important letter of the folder still waiting for the owner's reaction (awaiting_reaction).

The ledger is one file, mail_reports.json: per letter {important, judged, reports, first_at, last_at, feedback, from,
subject, date}."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from typing import Any

from app import file_cache

from app.logging_setup import log_event

# Two list calls of one report run must not report the same letter twice; the next report must.
SAME_REPORT_S = 10 * 60
# The importance judgement's version: letters judged by an older definition are judged again when listed.
JUDGED = 2
IMPORTANT_WORDS = ("in the report, say that you consider this letter important and are therefore waiting for the "
                   "owner's reaction to it")


def rules_fingerprint(rules: list[str]) -> str:
    """Which set of the owner's rules a letter was judged by."""
    return hashlib.sha1("\n".join(sorted(rules)).encode("utf-8")).hexdigest()[:12]


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "mail_reports.json"


def load(workspace_dir: str) -> dict[str, Any]:
    data = file_cache.read(_path(workspace_dir), json.loads, dict)
    return data if isinstance(data, dict) else {}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(data) > 20000:   # the oldest letters go first, never one still waiting for the owner
        old = sorted((k for k, e in data.items() if not (e.get("important") and not e.get("feedback"))),
                     key=lambda k: data[k].get("last_at") or 0)
        for key in old[:5000]:
            data.pop(key)
    tmp = path.with_suffix(".tmp")
    text = json.dumps(data, ensure_ascii=False) + "\n"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    file_cache.remember(path, json.loads, data, text)


def key_of(address: str, folder: str, message: dict[str, Any]) -> str:
    return f"{address.lower()}|{folder}|{message.get('uid')}"


def status_of(entry: dict[str, Any] | None, now: float) -> tuple[str, str]:
    """(code, words for the model). code: new | repeat | skip | done."""
    entry = entry or {}
    if not entry.get("important"):
        if entry.get("reports"):
            return "done", "not important, already dealt with: do not mention it"
        return "skip", ("not important (a mailing, a promotion, a routine notice): do NOT report it; pass its uid to "
                        "email_reported so it is marked read")
    if entry.get("feedback"):
        return "done", "important; the owner has reacted to it: do not report it again"
    if not entry.get("reports"):
        return "new", f"IMPORTANT, not reported yet: report it; {IMPORTANT_WORDS}"
    if now - (entry.get("last_at") or 0) < SAME_REPORT_S:
        return "done", "important; already in the report being written now: do not repeat it within this report"
    return "repeat", ("IMPORTANT, the owner has not reacted to it yet: report it again in this report, as in every "
                      f"report until the owner reacts; {IMPORTANT_WORDS}")


def _brief(m: dict[str, Any]) -> dict[str, str]:
    return {k: str(m.get(k) or "")[:200] for k in ("from", "subject", "date") if m.get(k)}


async def annotate(workspace_dir: str, address: str, folder: str, messages: list[dict[str, Any]]) -> None:
    """Adds `report` (what to do with the letter), `reportCode` and `important` to every message of a list, judges the
    importance of letters not yet judged by the current definition, and remembers who wrote each and about what."""
    from app import instruction_memory
    from app.microagents.mail_importance import important_numbers

    ledger = load(workspace_dir)
    now = time.time()
    listed = [m for m in messages if isinstance(m, dict)]
    rules = [i.text for i in instruction_memory.load_instructions(workspace_dir)]
    rules_key = rules_fingerprint(rules)

    def stale(m: dict[str, Any]) -> bool:
        entry = ledger.get(key_of(address, folder, m)) or {}
        if entry.get("feedback"):
            return False
        # An important letter still waiting for the owner is judged again when his rules changed since: a new "do not
        # report X" must also silence the letters of X that are already waiting (2026-12-18: rules lost in an import and
        # given again did not reach letters judged before).
        return entry.get("judged") != JUDGED or (bool(entry.get("important")) and entry.get("rules") != rules_key)

    fresh = [m for m in listed if stale(m)]
    judged: set[int] | None = None
    if fresh:
        from app import dialogue_log

        judged = await important_numbers(rules, [
            {"from": str(m.get("from") or ""), "subject": str(m.get("subject") or ""),
             "preview": str(m.get("preview") or m.get("snippet") or m.get("text") or "")} for m in fresh],
            recent=dialogue_log.recent_exchange(workspace_dir))
    for n, m in enumerate(fresh, 1):
        entry = ledger.setdefault(key_of(address, folder, m), {"reports": 0, "last_at": 0})
        # When it cannot be judged the letter counts as important and is judged again next time: nothing is dropped on
        # a guess.
        entry["important"] = True if judged is None else n in judged
        if judged is not None:
            entry["judged"] = JUDGED
            entry["rules"] = rules_key
    for m in listed:
        ledger.setdefault(key_of(address, folder, m), {"reports": 0, "last_at": 0}).update(_brief(m))
    if listed:
        _save(workspace_dir, ledger)
    for m in listed:
        entry = ledger.get(key_of(address, folder, m))
        code, words = status_of(entry, now)
        m["important"] = bool(entry and entry.get("important"))
        m["report"] = words
        m["reportCode"] = code


def awaiting_reaction(workspace_dir: str, address: str, folder: str, listed_uids: set[Any]) -> list[dict[str, Any]]:
    """The important letters of this folder still waiting for the owner's reaction that are not in the list just made
    (older than its window, or filtered out by it), each with what to do with it."""
    now = time.time()
    prefix = f"{address.lower()}|{folder}|"
    listed = {str(u) for u in listed_uids}
    out = []
    for key, entry in load(workspace_dir).items():
        if not key.startswith(prefix) or not entry.get("important") or entry.get("feedback"):
            continue
        uid = key[len(prefix):]
        if uid in listed:
            continue
        code, words = status_of(entry, now)
        if code in ("new", "repeat"):
            out.append({"uid": int(uid) if uid.isdigit() else uid, **_brief(entry), "important": True,
                        "reportCode": code, "report": words})
    return sorted(out, key=lambda m: str(m["uid"]))


def record_reported(workspace_dir: str, address: str, folder: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Notes that the letters were reported (or, if not important, passed over); returns the ones that are not
    important (to be marked read)."""
    ledger = load(workspace_dir)
    now = time.time()
    to_mark = []
    for m in messages:
        entry = ledger.setdefault(key_of(address, folder, m), {"important": True})
        entry["reports"] = int(entry.get("reports") or 0) + 1
        entry["first_at"] = entry.get("first_at") or now
        entry["last_at"] = now
        if not entry.get("important"):
            to_mark.append(m)
    _save(workspace_dir, ledger)
    log_event("plugin:email", "mail_reported", count=len(messages), to_mark=len(to_mark))
    return to_mark


def record_feedback(workspace_dir: str, address: str, folder: str, messages: list[dict[str, Any]]) -> None:
    ledger = load(workspace_dir)
    for m in messages:
        entry = ledger.setdefault(key_of(address, folder, m), {"important": True})
        entry["feedback"] = True
        entry["last_at"] = time.time()
    _save(workspace_dir, ledger)


def blocks_read_mark(workspace_dir: str, address: str, folder: str, uid: Any) -> str:
    """Why the letter may not be marked read now ("" when it may): an important letter waits for the owner's reaction,
    reported or not yet (a bulk "mark all read" must not swallow one either)."""
    entry = load(workspace_dir).get(f"{address.lower()}|{folder}|{uid}") or {}
    if entry.get("important") and not entry.get("feedback"):
        return ("This letter is important and the owner has not reacted to it yet, so it stays unread. When the owner "
                "answers, decides or says it is dealt with, call email_feedback; it marks the letter read.")
    return ""
