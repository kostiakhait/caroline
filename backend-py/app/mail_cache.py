"""The mail page's copy of what it was shown, kept on this computer (the owner, 2026-12-30: "Письма давай кэшить на компьютере").

Kept in Caroline's workspace (mail-cache/): the first page of letters of every folder the page read, every letter it opened,
and the mailboxes' folders and counts. The page shows them at once and the server is asked behind them, so a folder is never
shown empty while it is being read. Nothing here talks to a mail server: what is kept is only what email:* already answered,
and it is corrected by the next answer (and at once by the page's own actions: marks, moves, deletions).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from app.workspace_dir import WORKSPACE_DIR

LIST_MAX = 200                         # letters kept of one folder (the page reads 50 at a time)
BODIES_MAX_BYTES = 300 * 1024 * 1024   # opened letters kept; the ones read longest ago go first
_PRUNE_EVERY = 25                      # opened letters kept between two looks at the size of the folder
_puts = 0


def _dir(*parts: str) -> Path:
    return Path(WORKSPACE_DIR, "mail-cache", *parts)


def _key(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode("utf-8")).hexdigest()


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _uid(letter_id: str) -> int:
    try:
        return int(json.loads(letter_id)[2])
    except (ValueError, IndexError, TypeError):
        return 0


def newest_first(letters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(letters, key=lambda m: (m.get("date") or 0, _uid(m.get("id") or "")), reverse=True)


# ---- the letters of a folder -----------------------------------------------------------------------------------------

def _list_path(account: str, folder: str) -> Path:
    return _dir("lists") / (_key(account.lower(), folder) + ".json")


def get_list(account: str, folder: str) -> dict[str, Any] | None:
    """{"letters": [...], "cursor": {account: uid} or {}} as the server last gave them, or None when this folder was never read."""
    data = _read(_list_path(account, folder))
    return data if isinstance(data, dict) and isinstance(data.get("letters"), list) else None


def put_list(account: str, folder: str, letters: list[dict[str, Any]], cursor: dict[str, Any]) -> None:
    ordered = newest_first(letters)
    kept = ordered[:LIST_MAX]
    if len(ordered) > LIST_MAX:
        # the oldest ones went: "more" goes on from the last letter kept (beforeUid = the last uid the page has)
        try:
            uid = json.loads(kept[-1]["id"])[2]
            cursor = {account.lower(): int(uid) if str(uid).isdigit() else uid}
        except (ValueError, IndexError, KeyError, TypeError):
            pass
    _write(_list_path(account, folder), {"account": account.lower(), "folder": folder, "at": time.time(),
                                         "letters": kept, "cursor": cursor})


def add_to_list(account: str, folder: str, added: list[dict[str, Any]]) -> None:
    """Letters that came after the newest one kept go on top of the kept ones."""
    data = get_list(account, folder)
    if data is None or not added:
        return
    have = {m.get("id") for m in data["letters"]}
    put_list(account, folder, [m for m in added if m.get("id") not in have] + data["letters"], data.get("cursor") or {})


def _change(letter_ids: list[str], change: Any) -> None:
    groups: dict[tuple[str, str], set[str]] = {}
    for letter_id in letter_ids:
        try:
            account, folder, _ = json.loads(letter_id)
        except (ValueError, TypeError):
            continue
        groups.setdefault((str(account).lower(), str(folder)), set()).add(letter_id)
    for (account, folder), ids in groups.items():
        data = get_list(account, folder)
        if data is not None:
            try:
                put_list(account, folder, change(data["letters"], ids), data.get("cursor") or {})
            except OSError:
                forget_folder(account, folder)   # a kept list that cannot be corrected is not shown again


def mark(letter_ids: list[str], seen: bool) -> None:
    def change(letters: list[dict[str, Any]], ids: set[str]) -> list[dict[str, Any]]:
        for m in letters:
            if m.get("id") in ids:
                m["seen"] = seen
        return letters

    _change(letter_ids, change)


def drop(letter_ids: list[str]) -> None:
    """Letters that left their folder (moved, deleted, archived): out of its kept list and their kept text is forgotten."""
    _change(letter_ids, lambda letters, ids: [m for m in letters if m.get("id") not in ids])
    for letter_id in letter_ids:
        _unlink(_body_path(letter_id))


def _unlink(path: Path) -> None:
    """The page's own action is done on the server: a kept file that cannot go now never turns it into an error."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def forget_folder(account: str, folder: str) -> None:
    _unlink(_list_path(account, folder))


def forget_account(account: str) -> None:
    """A mailbox removed from the page: nothing of it stays on this computer."""
    account = account.lower()
    for kind in ("lists", "bodies"):
        for path in _dir(kind).glob("*.json"):
            data = _read(path)
            if isinstance(data, dict) and data.get("account") == account:
                _unlink(path)


# ---- opened letters --------------------------------------------------------------------------------------------------

def _body_path(letter_id: str) -> Path:
    return _dir("bodies") / (_key(letter_id) + ".json")


def get_body(letter_id: str) -> dict[str, Any] | None:
    path = _body_path(letter_id)
    data = _read(path)
    if not isinstance(data, dict) or not isinstance(data.get("letter"), dict):
        return None
    try:
        os.utime(path)     # read now: it is kept longer than the ones read long ago
    except OSError:
        pass
    return data["letter"]


def put_body(letter_id: str, letter: dict[str, Any]) -> None:
    global _puts
    try:
        account = str(json.loads(letter_id)[0]).lower()
    except (ValueError, TypeError, IndexError):
        return
    _write(_body_path(letter_id), {"account": account, "letter": letter})
    _puts += 1
    if _puts % _PRUNE_EVERY == 1:
        _prune()


def _prune() -> None:
    files = []
    for path in _dir("bodies").glob("*.json"):
        try:
            st = path.stat()
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, path))
    total = sum(size for _, size, _ in files)
    if total <= BODIES_MAX_BYTES:
        return
    for _, size, path in sorted(files):
        path.unlink(missing_ok=True)
        total -= size
        if total <= BODIES_MAX_BYTES * 0.9:
            return


# ---- the mailboxes' folders and counts -------------------------------------------------------------------------------

def get_state() -> dict[str, Any] | None:
    data = _read(_dir() / "state.json")
    return data if isinstance(data, dict) and isinstance(data.get("counts"), dict) else None


def put_state(state: dict[str, Any]) -> None:
    _write(_dir() / "state.json", {key: state.get(key) for key in ("accounts", "counts", "problems", "vault")})
