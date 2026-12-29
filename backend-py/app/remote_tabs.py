"""The tabs of the account's other machines (owner, 2026-12-27: local tabs and remote tabs; for a remote tab she works as a
companion, the machine the tab lives on does the work).

On the server, under the account's own tree (companion_api's var:*Mine):
  machines/<machine>/info                       {"host", "seen" (ms), "tabs": [{"id", "name", "mode", "available", "state", "reason"}]}
  machines/<machine>/tabs/<tab>/history_v2      what that tab's window shows ({"v": 2, "entries": [...]})
  machines/<machine>/tabs/<tab>/att/<attId>     one attachment, written once
  machines/<machine>/tabs/<tab>/inbox/<msgId>   what other devices send to it: a message ({"text", "attachments"}), Stop
                                                ({"stop": true}) or a command ({"op": "mode" | "rename" | "clear" | "close", ...})
Each machine writes only its own machines/<id>/ (companion_api publishes it) and reads the others' (here).

A remote tab is opened in a window as chat.html?tab=r.<machine>.<tab>: the same page as a local tab. Its WebSocket is served by
RemoteWindow, which has no session of its own: what is typed goes to that tab's inbox, what that tab shows comes back from its
history_v2, its lamp and mode from that machine's info. The settings and everything else the page asks are this machine's."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, Awaitable, Callable

from app.logging_setup import log_event

PREFIX = "r."
ROOT = "machines"
MODES = ("claude", "sw", "openai")
_MACHINE_OK = re.compile(r"^[0-9a-f]{8,64}$")


def info_key(machine: str) -> str:
    return f"{ROOT}/{machine}/info"


def tab_key(machine: str, tab: str, sub: str) -> str:
    return f"{ROOT}/{machine}/tabs/{tab}/{sub}"


def remote_id(machine: str, tab: str) -> str:
    return f"{PREFIX}{machine}.{tab}"


def parse(tab_id: str) -> tuple[str, str] | None:
    """(machine, tab) of a remote tab id, None for a local one."""
    if not isinstance(tab_id, str) or not tab_id.startswith(PREFIX):
        return None
    machine, _, tab = tab_id[len(PREFIX):].partition(".")
    if not _MACHINE_OK.match(machine) or not tab.isdigit():
        return None
    return machine, tab


def now_ms() -> int:
    return int(time.time() * 1000)


# --- other machines, as the server last told ------------------------------------------------------------------------

def online_for_s() -> float:
    """A machine whose info is older than two of its refreshes is shown as not online."""
    from app.plugins.companion_api import TAB_LIST_REFRESH_S
    return 2 * TAB_LIST_REFRESH_S


_machines: dict[str, dict[str, Any]] = {}
_listeners: list[Callable[[], None]] = []


def on_change(listener: Callable[[], None]) -> None:
    _listeners.append(listener)


def _changed() -> None:
    for listener in list(_listeners):
        try:
            listener()
        except Exception as exc:  # noqa: BLE001 -- a listener must never break the refresh
            log_event("remote_tabs", "listener_failed", error=str(exc)[:200])


async def refresh(workspace_dir: str) -> bool:
    """Reads the other machines' info. True if what is known changed."""
    from app.machine import machine_id
    from app.plugins import companion_api as api
    me = machine_id(workspace_dir)
    found: dict[str, dict[str, Any]] = {}
    for machine in await api.list_mine(ROOT):
        if machine == me or not _MACHINE_OK.match(str(machine)):
            continue
        info = await api.get_mine(info_key(machine))
        if isinstance(info, dict):
            found[machine] = info
    return set_known(found)


_shown: list[dict[str, Any]] | None = None   # the directory as last told to the listeners


def set_known(machines: dict[str, dict[str, Any]]) -> bool:
    """Takes what the other machines are. True, and the listeners are told, if what the tab strip shows changed (a tab, a
    name, a mode, a lamp, a machine that stopped being online)."""
    global _shown
    _machines.clear()
    _machines.update(machines)
    now = directory()
    if now == _shown:
        return False
    _shown = now
    _changed()
    return True


def machine_info(machine: str) -> dict[str, Any] | None:
    return _machines.get(machine)


def is_online(info: dict[str, Any], at_ms: int | None = None) -> bool:
    seen = int(info.get("seen") or 0)
    return ((at_ms if at_ms is not None else now_ms()) - seen) <= online_for_s() * 1000


def lamp(state: str | None, online: bool) -> str:
    """The lamp of the chat's status bar (chat.js updateBackendLamp): red error, yellow no link or recovering, green ready,
    blinking green working."""
    if not online:
        return "yellow"
    if state == "error":
        return "red"
    if state == "recovering":
        return "yellow"
    if state == "working":
        return "green-blink"
    return "green"


def tab_of(machine: str, tab: str) -> dict[str, Any] | None:
    info = _machines.get(machine) or {}
    for t in info.get("tabs") or []:
        if isinstance(t, dict) and str(t.get("id")) == tab:
            return t
    return None


def directory(at_ms: int | None = None) -> list[dict[str, Any]]:
    """The other machines and their tabs, as the tab strip and the phone show them."""
    out: list[dict[str, Any]] = []
    for machine, info in sorted(_machines.items(), key=lambda kv: (str(kv[1].get("host") or "").lower(), kv[0])):
        online = is_online(info, at_ms)
        tabs = [t for t in (info.get("tabs") or []) if isinstance(t, dict) and str(t.get("id", "")).isdigit()]
        if not tabs:
            continue   # a machine whose window has not said its tabs yet has nothing to open
        out.append({
            "machine": machine,
            "host": str(info.get("host") or machine[:8]),
            "online": online,
            "seen": int(info.get("seen") or 0),
            "tabs": [{
                "id": remote_id(machine, str(t["id"])),
                "tab": str(t["id"]),
                "name": str(t.get("name") or f"Tab {t['id']}"),
                "mode": t.get("mode") or "claude",
                "available": t.get("available") or {},
                "state": t.get("state") or "ready",
                "reason": t.get("reason") or "",
                "lamp": lamp(t.get("state"), online),
                "closable": len(tabs) > 1,
            } for t in tabs],
        })
    return out


# --- commands to another machine's tab -------------------------------------------------------------------------------

async def send(workspace_dir: str, machine: str, tab: str, payload: dict[str, Any]) -> str:
    """Puts one message or command into that tab's inbox. Returns its id."""
    from app.machine import machine_id
    from app.plugins import companion_api as api
    msg_id = uuid.uuid4().hex
    await api.set_mine(tab_key(machine, tab, f"inbox/{msg_id}"), {**payload, "ts": now_ms(), "from": machine_id(workspace_dir)})
    log_event("remote_tabs", "sent", machine=machine, tab=tab, kind=payload.get("op") or ("stop" if payload.get("stop") else "message"))
    return msg_id


def command_error(machine: str, tab: str, cmd: dict[str, Any]) -> str | None:
    """Why a command cannot go to that tab, None if it can."""
    info = _machines.get(machine)
    t = tab_of(machine, tab)
    if info is None or t is None:
        return "That tab is not known."
    op = cmd.get("op")
    if op == "mode":
        mode = cmd.get("mode")
        if mode not in MODES:
            return "mode must be 'claude', 'sw' or 'openai'"
        if not (t.get("available") or {}).get(mode):
            return f"{mode} is not available on {info.get('host') or machine}."
    elif op == "rename":
        if not str(cmd.get("name") or "").strip():
            return "A name is needed."
    elif op == "close":
        if len([x for x in info.get("tabs") or [] if isinstance(x, dict)]) <= 1:
            return "The last tab of a machine is not closed."
    elif op != "clear":
        return f"unknown command: {op}"
    return None


async def command(workspace_dir: str, tab_id: str, cmd: dict[str, Any]) -> str | None:
    """A command from this machine's tab strip to a remote tab. Returns an error text, None when it was sent."""
    where = parse(tab_id)
    if where is None:
        return "Not a remote tab."
    machine, tab = where
    payload = {"op": cmd.get("op")}
    if cmd.get("op") == "mode":
        payload["mode"] = cmd.get("mode")
    if cmd.get("op") == "rename":
        payload["name"] = str(cmd.get("name") or "").strip()[:80]
    error = command_error(machine, tab, payload)
    if error:
        return error
    await send(workspace_dir, machine, tab, payload)
    return None


# --- a remote tab's window -------------------------------------------------------------------------------------------

LocalControl = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def _key(entry: dict[str, Any]) -> str:
    return f"{entry.get('role')}|{entry.get('ts')}|{entry.get('text') or ''}"


class RemoteWindow:
    """One window (chat.html) of a remote tab. `send_json` is the window's socket, `local_control` answers what is this
    machine's (settings and the like). `poll_s` is how often the tab's conversation and lamp are looked at."""

    def __init__(self, workspace_dir: str, tab_id: str, send_json: Callable[[dict[str, Any]], Awaitable[None]],
                 local_control: LocalControl, poll_s: float) -> None:
        where = parse(tab_id)
        if where is None:
            raise ValueError(f"not a remote tab: {tab_id}")
        self.workspace_dir = workspace_dir
        self.tab_id = tab_id
        self.machine, self.tab = where
        self.send_json = send_json
        self.local_control = local_control
        self.poll_s = poll_s
        self.seen: set[str] = set()        # entries the window has
        self.own: list[str] = []           # texts typed here that have not come back in the tab's history yet
        self.primed = False                # the window has been given the conversation once (get_history / reconcile)
        self.sent_status: tuple[str, str] | None = None
        self.sent_mode: str | None = None
        self.attachments: dict[str, dict[str, Any]] = {}

    # what the tab is, from the machine's info
    def _status(self) -> tuple[str, str]:
        info = _machines.get(self.machine)
        t = tab_of(self.machine, self.tab)
        if info is None or t is None:
            return "error", "This tab is not on its machine any more."
        host = str(info.get("host") or self.machine[:8])
        if not is_online(info):
            seen = int(info.get("seen") or 0)
            when = time.strftime("%H:%M", time.localtime(seen / 1000)) if seen else "?"
            return "recovering", f"{host} is not online (last seen {when})."
        return str(t.get("state") or "ready"), str(t.get("reason") or "")

    def _mode_response(self) -> dict[str, Any]:
        t = tab_of(self.machine, self.tab) or {}
        available = {m: bool((t.get("available") or {}).get(m)) for m in MODES}
        mode = t.get("mode") if t.get("mode") in MODES else "claude"
        return {"type": "control_response", "op": "chat_mode_get", "ok": True,
                "stdout": json.dumps({"mode": mode, "eligible": available["sw"], "available": available})}

    async def _entries(self) -> list[dict[str, Any]]:
        from app.plugins import companion_api as api
        raw = await api.get_mine(tab_key(self.machine, self.tab, "history_v2"))
        entries = raw.get("entries") if isinstance(raw, dict) else None
        return [e for e in entries or [] if isinstance(e, dict) and e.get("role") in ("user", "assistant")]

    async def _with_bytes(self, entry: dict[str, Any]) -> dict[str, Any]:
        from app.plugins import companion_api as api
        atts = []
        for att in entry.get("attachments") or []:
            if not isinstance(att, dict):
                continue
            full = {k: att.get(k) for k in ("name", "mimeType", "tooLarge") if att.get(k) is not None}
            att_id = att.get("attId")
            if isinstance(att_id, str) and att_id:
                if att_id not in self.attachments:
                    try:
                        got = await api.get_mine(tab_key(self.machine, self.tab, f"att/{att_id}"))
                    except Exception as exc:  # noqa: BLE001 -- the chip is shown without its bytes
                        log_event("remote_tabs", "attachment_read_failed", tab_id=self.tab_id, error=str(exc)[:200])
                        got = None
                    if isinstance(got, dict):
                        self.attachments[att_id] = got
                got = self.attachments.get(att_id) or {}
                if got.get("dataBase64"):
                    full["dataBase64"] = got["dataBase64"]
                    full.setdefault("mimeType", got.get("mimeType"))
            atts.append(full)
        return {"role": entry.get("role"), "text": entry.get("text") or "", "ts": entry.get("ts"), "attachments": atts}

    async def _history(self) -> list[dict[str, Any]]:
        entries = await self._entries()
        for e in entries:
            self.seen.add(_key(e))
        self.primed = True
        return [await self._with_bytes(e) for e in entries]

    async def _reconcile(self, client: list[Any]) -> list[dict[str, Any]]:
        have = {(e.get("role"), e.get("text")) for e in client if isinstance(e, dict)}
        entries = await self._entries()
        missing = []
        for e in entries:
            self.seen.add(_key(e))
            if (e.get("role"), e.get("text")) not in have:
                missing.append(await self._with_bytes(e))
        self.primed = True
        return missing

    async def tick(self) -> None:
        """Brings the window up to date: lamp, mode, and what the tab said or was told since."""
        status = self._status()
        if status != self.sent_status:
            self.sent_status = status
            await self.send_json({"type": "status", "state": status[0], "reason": status[1]})
        mode_response = self._mode_response()
        if mode_response["stdout"] != self.sent_mode:
            self.sent_mode = mode_response["stdout"]
            await self.send_json(mode_response)
        if not self.primed:
            return
        for e in await self._entries():
            key = _key(e)
            if key in self.seen:
                continue
            self.seen.add(key)
            text = e.get("text") or ""
            if e.get("role") == "user":
                if text in self.own:
                    self.own.remove(text)   # typed here: the window has it already
                    continue
                full = await self._with_bytes(e)
                await self.send_json({"type": "user_message_echo", "text": text, "attachments": full["attachments"]})
            else:
                full = await self._with_bytes(e)
                await self.send_json({"type": "sdk_message", "message": {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}})
                await self.send_json({"type": "sdk_message", "message": {"type": "result", "subtype": "success"}})

    async def handle(self, data: dict[str, Any]) -> None:
        """One message from the window."""
        kind = data.get("type")
        if kind == "user_message":
            text = str(data.get("text") or "")
            atts = data.get("attachments") if isinstance(data.get("attachments"), list) else []
            if text.strip() or atts:
                self.own.append(text)
                await send(self.workspace_dir, self.machine, self.tab, {"text": text, "attachments": atts})
            return
        if kind == "interrupt":
            await send(self.workspace_dir, self.machine, self.tab, {"stop": True})
            return
        if kind != "control_request":
            return
        op = data.get("op")
        request_id = data.get("requestId")

        def reply(ok: bool = True, stdout: str | None = None, stderr: str | None = None) -> dict[str, Any]:
            r: dict[str, Any] = {"type": "control_response", "op": op, "ok": ok, "requestId": request_id}
            if stdout is not None:
                r["stdout"] = stdout
            if stderr is not None:
                r["stderr"] = stderr
            return r

        if op == "get_history":
            response = reply(stdout=json.dumps(await self._history(), ensure_ascii=False))
        elif op == "transcript_reconcile":
            client = data.get("entries") if isinstance(data.get("entries"), list) else []
            response = reply(stdout=json.dumps(await self._reconcile(client), ensure_ascii=False))
        elif op == "chat_mode_get":
            response = {**self._mode_response(), "requestId": request_id}
            self.sent_mode = response["stdout"]
        elif op in ("chat_mode_set", "clear_tab"):
            cmd = {"op": "mode", "mode": data.get("mode")} if op == "chat_mode_set" else {"op": "clear"}
            error = command_error(self.machine, self.tab, cmd)
            if error is None:
                await send(self.workspace_dir, self.machine, self.tab, cmd)
                if op == "clear_tab":
                    self.seen.clear()
                    self.own.clear()
            response = reply(ok=error is None, stderr=error)
        elif op in ("visible_transcript_set", "speech_state", "close_tab"):
            response = reply()   # a remote tab's window is not mirrored from here, has no session here, is closed by its command
        else:
            response = await self.local_control(data)
        await self.send_json(response)

    async def serve(self, receive_json: Callable[[], Awaitable[dict[str, Any]]]) -> None:
        """Runs the window until its socket goes."""
        async def poll() -> None:
            while True:
                try:
                    await self.tick()
                except Exception as exc:  # noqa: BLE001 -- the next look tries again
                    log_event("remote_tabs", "tick_failed", tab_id=self.tab_id, error=str(exc)[:300])
                await asyncio.sleep(self.poll_s)

        poller = asyncio.create_task(poll())
        try:
            while True:
                data = await receive_json()
                try:
                    await self.handle(data)
                except Exception as exc:  # noqa: BLE001 -- told to the window, the socket stays
                    log_event("remote_tabs", "handle_failed", tab_id=self.tab_id, kind=data.get("type"), error=str(exc)[:300])
                    if data.get("type") == "control_request":
                        await self.send_json({"type": "control_response", "op": data.get("op"), "ok": False,
                                              "stderr": str(exc)[:300], "requestId": data.get("requestId")})
        finally:
            poller.cancel()


def start_refresh_loop(workspace_dir: str, interval_s: float, signed_in: Callable[[], bool]) -> "asyncio.Task[None]":
    """Keeps the other machines' info fresh while signed in."""
    from app.task_supervisor import supervise

    async def _loop() -> None:
        while True:
            await asyncio.sleep(interval_s)
            if not signed_in():
                continue
            try:
                await refresh(workspace_dir)
            except Exception as exc:  # noqa: BLE001 -- the next tick tries again
                log_event("remote_tabs", "refresh_failed", error=str(exc)[:300])

    return supervise("remote_tabs", _loop)
