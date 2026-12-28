"""The message bus of Akinakes agents (PLAN-AKINAKES-AGENTS section 2).

Built on the Akinakes bus (akinakes/agent_bus: an envelope plus a payload, publish, poll, matching by rules), but inside
Caroline's own process and on the owner's device: one SQLite file in the workspace, reached only from this process. There
is no server part.

Participants: every agent (`agent:<id>`) and every tab of Caroline on this device (`tab:<id>`). A message is either
addressed (`to`) or sent to a field of work (`domain`): the agent that declared that domain and has the fewest messages
waiting gets it. A reply carries the `chain` of the message it answers, so a talk can be followed.

A message is delivered once: `poll` hands it over and marks it. `pending` counts what waits without handing it over."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app import workspace_dir as _ws

DB_NAME = "akinakes_bus.db"
_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_conn_path: str | None = None


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _path() -> Path:
    return Path(_ws.WORKSPACE_DIR) / DB_NAME


def _db() -> sqlite3.Connection:
    """One connection per database file (the tests move the workspace, so the path is checked each time)."""
    global _conn, _conn_path
    path = str(_path())
    if _conn is None or _conn_path != path:
        if _conn is not None:
            _conn.close()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(path, check_same_thread=False, timeout=15)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY, chain TEXT NOT NULL, sender TEXT NOT NULL, recipient TEXT,
                domain TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS deliveries (
                message_id TEXT NOT NULL, receiver TEXT NOT NULL, delivered TEXT,
                PRIMARY KEY (message_id, receiver));
            CREATE TABLE IF NOT EXISTS members (
                uid TEXT PRIMARY KEY, domains TEXT NOT NULL, updated TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS deliveries_by_receiver ON deliveries (receiver, delivered);
            CREATE INDEX IF NOT EXISTS messages_by_chain ON messages (chain, created);
            """
        )
        _conn_path = path
    return _conn


def agent_uid(agent_id: str) -> str:
    return f"agent:{agent_id}"


def tab_uid(tab_id: str) -> str:
    return f"tab:{tab_id}"


def register(uid: str, domains: list[str] | None = None) -> None:
    """Declares a participant and the fields of work an agent takes (`scope.domains` of Akinakes)."""
    clean = sorted({d.strip().lower() for d in (domains or []) if d and d.strip()})
    with _lock:
        db = _db()
        db.execute("INSERT INTO members (uid, domains, updated) VALUES (?, ?, ?) "
                   "ON CONFLICT(uid) DO UPDATE SET domains = excluded.domains, updated = excluded.updated",
                   (uid, json.dumps(clean), _now()))
        db.commit()


def unregister(uid: str) -> None:
    """A participant leaves: what waited for it is dropped (a deleted agent keeps no trace on the bus)."""
    with _lock:
        db = _db()
        db.execute("DELETE FROM members WHERE uid = ?", (uid,))
        db.execute("DELETE FROM deliveries WHERE receiver = ?", (uid,))
        db.execute("DELETE FROM messages WHERE sender = ? OR recipient = ?", (uid, uid))
        db.execute("DELETE FROM deliveries WHERE message_id NOT IN (SELECT id FROM messages)")
        db.commit()


def members() -> dict[str, list[str]]:
    with _lock:
        return {r["uid"]: json.loads(r["domains"]) for r in _db().execute("SELECT uid, domains FROM members")}


def _waiting(db: sqlite3.Connection, uid: str) -> int:
    return db.execute("SELECT COUNT(*) FROM deliveries WHERE receiver = ? AND delivered IS NULL", (uid,)).fetchone()[0]


def _match_domain(db: sqlite3.Connection, domain: str, sender: str) -> str | None:
    """The agent that declared the domain and has the fewest messages waiting (never the sender itself)."""
    want = domain.strip().lower()
    best: tuple[int, str] | None = None
    for row in db.execute("SELECT uid, domains FROM members WHERE uid LIKE 'agent:%'"):
        if row["uid"] == sender or want not in json.loads(row["domains"]):
            continue
        load = _waiting(db, row["uid"])
        if best is None or (load, row["uid"]) < best:
            best = (load, row["uid"])
    return best[1] if best else None


def publish(sender: str, text: str, *, to: str | None = None, domain: str | None = None, chain: str | None = None,
            kind: str = "message", data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Puts a message on the bus. Returns {id, chain, recipient} (recipient None: nobody took it yet, it waits for
    the first agent that declares the domain). Addressed to someone who is not on the bus: an error."""
    text = (text or "").strip()
    if not text:
        raise ValueError("a message needs text")
    if not to and not domain:
        raise ValueError("a message needs an addressee (to) or a field of work (domain)")
    with _lock:
        db = _db()
        recipient = to
        if to and to not in members():
            raise ValueError(f"{to} is not on the bus")
        if not recipient and domain:
            recipient = _match_domain(db, domain, sender)
        message_id = uuid.uuid4().hex[:12]
        chain_id = chain or message_id
        payload = {"text": text, "data": data or {}}
        db.execute("INSERT INTO messages (id, chain, sender, recipient, domain, kind, payload, created) VALUES (?,?,?,?,?,?,?,?)",
                   (message_id, chain_id, sender, to, (domain or "").strip().lower() or None, kind, json.dumps(payload, ensure_ascii=False), _now()))
        if recipient:
            db.execute("INSERT INTO deliveries (message_id, receiver) VALUES (?, ?)", (message_id, recipient))
        db.commit()
    return {"id": message_id, "chain": chain_id, "recipient": recipient}


def _attach_waiting_domain_messages(db: sqlite3.Connection, uid: str, domains: list[str]) -> None:
    """A message sent to a domain nobody had declared waits; the first agent that declares it receives it."""
    for domain in domains:
        rows = db.execute(
            "SELECT m.id FROM messages m WHERE m.domain = ? AND m.recipient IS NULL AND m.sender != ? "
            "AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.message_id = m.id)", (domain, uid)).fetchall()
        for row in rows:
            db.execute("INSERT OR IGNORE INTO deliveries (message_id, receiver) VALUES (?, ?)", (row["id"], uid))


def _row_to_message(row: sqlite3.Row) -> dict[str, Any]:
    payload = json.loads(row["payload"])
    return {"id": row["id"], "chain": row["chain"], "from": row["sender"], "to": row["recipient"], "domain": row["domain"],
            "kind": row["kind"], "text": payload.get("text", ""), "data": payload.get("data", {}), "at": row["created"]}


def pending(uid: str) -> int:
    with _lock:
        db = _db()
        domains = members().get(uid) or []
        if domains:
            _attach_waiting_domain_messages(db, uid, domains)
            db.commit()
        return _waiting(db, uid)


def poll(uid: str, limit: int = 20) -> list[dict[str, Any]]:
    """What waits for this participant, oldest first; handed over once."""
    with _lock:
        db = _db()
        domains = members().get(uid) or []
        if domains:
            _attach_waiting_domain_messages(db, uid, domains)
        rows = db.execute(
            "SELECT m.* FROM messages m JOIN deliveries d ON d.message_id = m.id "
            "WHERE d.receiver = ? AND d.delivered IS NULL ORDER BY m.created, m.rowid LIMIT ?", (uid, max(1, int(limit)))).fetchall()
        for row in rows:
            db.execute("UPDATE deliveries SET delivered = ? WHERE message_id = ? AND receiver = ?", (_now(), row["id"], uid))
        db.commit()
        return [_row_to_message(r) for r in rows]


def history(uid: str, limit: int = 200) -> list[dict[str, Any]]:
    """Everything this participant sent or was sent, oldest first (the agent's page shows it as its correspondence)."""
    with _lock:
        rows = _db().execute(
            "SELECT * FROM messages WHERE sender = ? OR recipient = ? ORDER BY created DESC, rowid DESC LIMIT ?",
            (uid, uid, max(1, int(limit)))).fetchall()
    return [_row_to_message(r) for r in reversed(rows)]


def chain_messages(chain: str) -> list[dict[str, Any]]:
    with _lock:
        rows = _db().execute("SELECT * FROM messages WHERE chain = ? ORDER BY created, rowid", (chain,)).fetchall()
    return [_row_to_message(r) for r in rows]


def trim(max_age_days: int = 30) -> int:
    """Delivered messages older than this are dropped (housekeeping, like Akinakes' cleanup)."""
    from datetime import timedelta
    cutoff = (datetime.now().astimezone() - timedelta(days=max_age_days)).isoformat(timespec="seconds")
    with _lock:
        db = _db()
        cur = db.execute("DELETE FROM messages WHERE created < ? AND id NOT IN "
                         "(SELECT message_id FROM deliveries WHERE delivered IS NULL)", (cutoff,))
        db.execute("DELETE FROM deliveries WHERE message_id NOT IN (SELECT id FROM messages)")
        db.commit()
        return cur.rowcount
