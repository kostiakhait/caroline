"""What the tests of Caroline's tasks share: a workspace of their own, sessions that record what they are told and answer as
the test says, accounts and limits that are only pretended. No engine, no network, no real workspace."""

from __future__ import annotations

import asyncio

from app import agent_bus, akinakes_agents as aa, limit_pauses, pseudo_tab, task_executors as te, workspace_dir as ws
from app.chat_session_mixins.retry_reconnect import RetryReconnectMixin
from app.durability import load_tab_session_id, save_tab_session_id

ENGINE = {"claude": ("claude", False), "openai": ("openai", False), "sw": ("openai", True)}


class Work:
    """The session of an executor or an agent's round."""

    _wait_for_limit = RetryReconnectMixin._wait_for_limit
    made: list["Work"] = []

    def __init__(self, tab_id, send, mode):
        self.tab_id, self._send, self.mode = tab_id, send, mode
        self.engine_kind, self.engine_sw = ENGINE[mode]
        self.resumed = load_tab_session_id(str(ws.WORKSPACE_DIR), tab_id, engine=mode)
        self.session_id = self.resumed or f"s{len(Work.made) + 1}"
        self.prompts, self.notes, self.attachments, self.queue = [], [], [], []
        self.api_retry_timer = self.one_shot_followup_timer = None
        self.turn_pending = self.ended = self.stopped = False
        self.conn_state = {"kind": "connected", "reason": "You've hit your session limit"}
        Work.made.append(self)

    def inject_proactive(self, text, attachments=None, **_kw):
        self.prompts.append(text)
        self.attachments.append(attachments or [])
        save_tab_session_id(str(ws.WORKSPACE_DIR), self.tab_id, self.session_id, engine=self.mode)
        return True

    def inject_own_note(self, text, **_kw):
        self.notes.append(text)
        return True

    def stop(self):
        self.stopped = True

    def dispose(self):
        self.ended = True
        for timer in (self.api_retry_timer, self.one_shot_followup_timer):
            if timer is not None:
                timer.cancel()

    async def says(self, text):
        await self._send({"type": "sdk_message", "message": {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}})

    async def ends(self, is_error=False):
        await self._send({"type": "sdk_message", "message": {"type": "result", "is_error": is_error}})

    async def meets_limit(self):
        self.api_retry_timer = self._wait_for_limit("cc_cli_limit_message", lambda: None)
        await self.ends(is_error=True)
        await asyncio.sleep(0)


class Dialogue:
    """The tab the owner talks in."""

    ended = turn_pending = False

    def __init__(self, tab="1", mode="claude"):
        self.tab_id, self.engine_kind, self.engine_sw = tab, *ENGINE[mode]
        self.conn_state, self.client = {"kind": "connected"}, object()
        self.queue, self.notes, self.told, self.restarts = [], [], [], 0

    def inject_own_note(self, text, **_kw):
        self.notes.append(text)
        self.turn_pending = True                     # as the real one (submit): the note's own turn runs now
        return True

    def inject_proactive(self, text, *_a, **_kw):
        self.notes.append(text)
        return True

    async def say_by_code(self, text):
        self.told.append(text)

    def force_restart(self):
        self.restarts += 1

    def _publish_status_if_changed(self):
        pass


class World:
    def __init__(self, folder, monkeypatch, mode="claude"):
        self.folder, self.mode, self.clock, self.accounts = folder, mode, 1000.0, {m: f"{m}-A" for m in ENGINE}
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(ws, "WORKSPACE_DIR", str(folder))
        monkeypatch.setattr(pseudo_tab, "WORKSPACE_DIR", str(folder))
        monkeypatch.setattr(pseudo_tab, "_mark_awaiting_retry", lambda *a: None)
        monkeypatch.setattr("app.memory_turns.start_service_turn", lambda *a, **k: None)
        monkeypatch.setattr("app.task_model.enabled", lambda tab_id: True)
        monkeypatch.setattr(limit_pauses, "account_of", lambda m: self.accounts.get(m))
        monkeypatch.setattr(limit_pauses.time, "monotonic", lambda: self.clock)

        async def funds():
            return True

        async def starts(real, pseudo_id, getter):
            from app.durability import load_chat_mode

            return Work(pseudo_id, pseudo_tab._make_pseudo_session_send(real, pseudo_id, getter), load_chat_mode(str(folder), pseudo_id))

        async def level(*_a):
            return None

        monkeypatch.setattr("app.topup_gate.has_funds", funds)
        monkeypatch.setattr("app.task_router._ask", level)
        monkeypatch.setattr("app.akinakes_agents.models_need_choice", lambda *a: False)
        monkeypatch.setattr(pseudo_tab, "_start_pseudo_session", starts)
        self.tabs = {"1": Dialogue("1", mode)}
        self.boot()

    def boot(self):
        """The process starts (again): nothing it held in memory is left, what is on disk is."""
        for d in (pseudo_tab._pseudo_sessions, pseudo_tab._gone, aa._running, aa._lost_ticks):
            d.clear()
        pseudo_tab._pseudo_sessions_starting.clear()
        te.reset_for_tests()
        limit_pauses.reset_for_tests()
        if agent_bus._conn is not None:
            agent_bus._conn.close()
            agent_bus._conn = None
        Work.made = []
        aa._get_target, aa._list_tabs = self.tabs.get, lambda: list(self.tabs)
        aa.install_hooks()
        te.install(self.tabs.get, lambda: list(self.tabs))
        agent_bus.register("tab:1")

    def close(self):
        self.boot()
        te.reset_for_tests()
        limit_pauses.reset_for_tests()
        aa._get_target = aa._list_tabs = None
        pseudo_tab.set_agent_hooks()
        pseudo_tab.set_activity_blocked(None)
        pseudo_tab.set_activity_keep(None)
        if agent_bus._conn is not None:
            agent_bus._conn.close()
            agent_bus._conn = None

    def work(self, activity_id):
        """The live session of this executor or agent."""
        return pseudo_tab.activity_session(activity_id)

    async def step(self, times=1, later=0.0):
        self.clock += later
        for _ in range(times):
            for tab in self.tabs.values():
                tab.turn_pending = False              # what it was told before is answered by now
            await aa.tick()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
