from __future__ import annotations

from app.chat_session_shared import *  # noqa: F401,F403 -- see that module's own header


class StopControlMixin:
    def _latch_owner_stop(self) -> None:
        """The owner's Stop (2026-12-28, owner: «После кнопки стоп работа может быть возобновлена только новым
        сообщением, пришедшим после нажатия кнопки» and «Не надо ничего выбрасывать!!!! Это все должно попасть в диалог
        со следующим пользовательским сообщением»). Live, tab 5: a message sent a second before the click sat in the
        merge window and started a turn three seconds after it, and the backend's own "agents were lost" note started
        another. Now nothing starts a turn until the owner's next message, and nothing is lost: the messages held for
        merging wait for it (their merge timer is cancelled, the next message joins them), and whatever else would have
        started a turn meanwhile -- a note of the backend's own, news from outside, a message that was still in the
        balance check at the click -- is kept and goes to the model in front of that message (_join_kept_after_stop)."""
        self._owner_stop_epoch = getattr(self, "_owner_stop_epoch", 0) + 1
        self._owner_stop_latched = True
        flush = getattr(self, "_held_user_flush", None)
        if flush is not None:
            flush.cancel()
        self._held_user_flush = None
        # The messages held for merging are kept the same way (and saved with the rest): the next message goes after them.
        held, self._held_user_messages = getattr(self, "_held_user_messages", None) or [], []
        kept = getattr(self, "_after_stop_kept", None) or []
        self._after_stop_kept = kept + [(text, list(attachments or [])) for text, attachments, _voice in held]
        self._save_after_stop()
        log_event("engine", "owner_stop_latched", tab_id=self.tab_id, held_messages=len(held))

    def _save_after_stop(self) -> None:
        """On disk with every change (2026-12-28, the owner): a restart before his next message loses nothing."""
        if getattr(self, "headless", False):
            return   # a background session is disposed with its stop; nothing of it waits for the owner
        from app.durability import save_after_stop

        save_after_stop(self.workspace_dir, self.tab_id, bool(getattr(self, "_owner_stop_latched", False)),
                        list(getattr(self, "_after_stop_kept", None) or []))

    def _restore_after_stop(self) -> None:
        """At the session's start: a Stop that held when the backend went down holds again, with what it kept."""
        if getattr(self, "headless", False):
            return
        from app.durability import load_after_stop

        latched, kept = load_after_stop(self.workspace_dir, self.tab_id)
        self._owner_stop_latched, self._after_stop_kept = latched, kept
        if latched or kept:
            log_event("engine", "owner_stop_restored", tab_id=self.tab_id, latched=latched, kept=len(kept))

    def _keep_until_owner_speaks(self, text: str, attachments: list[Any] | None = None) -> None:
        """A turn that would start while the owner's Stop holds: kept for his next message, not run."""
        kept = getattr(self, "_after_stop_kept", None)
        if kept is None:
            kept = self._after_stop_kept = []
        kept.append((str(text or ""), list(attachments or [])))
        self._save_after_stop()
        log_event("engine", "owner_stop_kept_for_next_message", tab_id=self.tab_id, kept=len(kept), text=str(text or "")[:160])

    def _join_kept_after_stop(self, text: str, attachments: list[Any]) -> tuple[str, list[Any]]:
        """The owner's first message after his Stop ends it, and takes along everything kept meanwhile, in order."""
        self._owner_stop_latched = False
        kept, self._after_stop_kept = getattr(self, "_after_stop_kept", None) or [], []
        self._save_after_stop()
        if not kept:
            return text, attachments
        log_event("engine", "owner_stop_kept_joined", tab_id=self.tab_id, count=len(kept))
        joined = "\n\n".join([t for t, _a in kept if t] + [text])
        return joined, [a for _t, atts in kept for a in atts] + list(attachments or [])

    def _forget_stopped_work(self) -> None:
        """The owner's Stop is final (2026-12-01, owner: "Нажатие кнопки STOP означает СТОП, повторный запуск этих же
        задач возможен только с указания владельца"): nothing of the stopped work is kept to be started again by itself
        -- not after a restart (the pending turn, the background operations saved for recovery), not when money comes
        back (turns queued for funds), not as the other parts of a split message, not by the background sessions this
        tab started, and not by a one-off follow-up the stopped turn set for itself. The owner starts any of it again
        with his own word."""
        from app import durability, memory_advisor

        ws, tab = self.workspace_dir, self.tab_id
        self.__dict__.pop("_turn_shown_texts", None)   # a promise of the stopped turn is not kept (_keep_promised_return)
        durability.clear_pending_turn(ws, tab)
        durability.clear_all_pending_operations(ws, tab)
        durability.clear_pending_api_retry(ws, tab)
        durability.clear_pending_one_shot_followup(ws, tab)
        dropped_funds = len(getattr(self, "funds_blocked_queued_turns", None) or [])
        self.funds_blocked_queued_turns = []
        dropped_funds += len(getattr(self, "login_blocked_queued_turns", None) or [])
        self.login_blocked_queued_turns = []          # Stop means stop: nothing held for the login goes on later either
        dropped_parts = len(memory_advisor.take_split_parts(tab))
        stopped_background = 0
        try:
            from app import pseudo_tab

            if not pseudo_tab.is_pseudo_tab_id(tab):
                from app import task_executors

                stopped_background += task_executors.stop_of_tab(tab)      # its tasks wait for the owner's word
                for pseudo_id, session in list(pseudo_tab._pseudo_sessions.items()):
                    if pseudo_tab.real_tab_id_from_pseudo(pseudo_id) == tab and session is not self:
                        session.stop()
                        stopped_background += 1
        except Exception as exc:  # noqa: BLE001 -- the tab itself is stopped either way
            log_event("engine", "owner_stop_background_failed", tab_id=tab, error=str(exc)[:200])
        cancelled_followups = self._cancel_followups_of_stopped_turn()
        log_event("engine", "owner_stop_forgot_work", tab_id=tab, funds_queued=dropped_funds, split_parts=dropped_parts,
                  background_sessions=stopped_background, followups=cancelled_followups)

    def _cancel_followups_of_stopped_turn(self) -> list[str]:
        """One-off reminders that THIS tab scheduled while the stopped turn ran: the stopped work's own way back."""
        started_ms = getattr(self, "last_real_user_turn_started_at_ms", None)
        if not self.turn_pending or not started_ms:
            return []
        try:
            from datetime import datetime

            from app.plugins import scheduler_plugin as sp

            ours = []
            for r in sp._load_reminders():
                if r.get("cron") or r.get("fired") or str(r.get("tabId") or "") != self.tab_id:
                    continue
                try:
                    created_ms = datetime.fromisoformat(str(r.get("createdAtIso"))).timestamp() * 1000
                except ValueError:
                    continue
                if created_ms >= started_ms:
                    ours.append(r["id"])
            for reminder_id in ours:
                sp.mark_cancelled(self.workspace_dir, reminder_id)
            if ours:
                sp._save_reminders([r for r in sp._load_reminders() if r.get("id") not in ours])
            return ours
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "owner_stop_followups_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return []

    def stop(self, by_owner: bool = True) -> None:
        """by_owner=False: Caroline's own stop of a turn (the memory service out of money, the permission guard), which
        keeps what is needed to start it again; every other stop is the owner's, and final (_forget_stopped_work)."""
        # Invalidates any narration comment already mid-generation for the
        # turn being stopped -- see _narration_stop_epoch's own comment.
        # Unconditional and first: both the early-return (between turns) and
        # the main path below must invalidate it the same way.
        self._narration_stop_epoch += 1
        if by_owner:
            self._latch_owner_stop()
            try:
                self._forget_stopped_work()
            except Exception as exc:  # noqa: BLE001 -- the stop itself goes on
                log_event("engine", "owner_stop_forget_failed", tab_id=self.tab_id, error=str(exc)[:200])
        # An explicit Stop also drops a turn waiting to be replayed.
        self._cancel_memory_replay()
        # Latched before the turn_pending check below: between turns nothing is
        # pending, yet the post-turn check is what re-arms the loop, so Stop must
        # still halt it. Cleared only by the next real user message.
        self._post_turn_checks_halted = True
        # A request queued behind a proactive turn (see small_model_queued_real_turns)
        # must not run right after an explicit Stop -- that's the opposite of what Stop means.
        self.small_model_queued_real_turns = []
        # Bug fix (2026-10-09), confirmed live ("дважды жал стоп -- нихуя не
        # остановилось"): input already queued for the engine but not yet
        # taken by it (a nudge, a reminder, a follow-up, an earlier message)
        # survived Stop and was fed to the fresh engine the moment it came
        # back up. Everything queued before the click goes; what the user
        # sends AFTER it is a new instruction and is kept.
        dropped_inputs = len(self.queue)
        self.queue.clear()
        self.compaction_queued_turns = []
        # The model learns about the Stop with the user's next message (see
        # submit()), never through a turn of its own.
        self._stop_note_pending = True
        # An explicit Stop must also cancel any pending "resumed question needs a visible answer" re-ask,
        # or the abandoned turn would start again on its own.
        self.resumed_unanswered_question = None
        # An explicit user Stop (this method) is a separate event from a permission-guard
        # stop (_on_permission_block_checked, which calls this SAME method) -- clear
        # whatever the guard was holding too, so stale state from before the click can't
        # wrongly block the user's own next message. The next real message re-evaluates
        # this from scratch (see _check_permission_guard's own submit()-time call site).
        self.pending_unapproved_action = None
        # Bug fix (2026-10-09), confirmed live: these two timers used to be
        # cleared only at the very end of this method, AFTER the "nothing is
        # pending" early return just below. A tab stuck on a usage cap spends
        # almost all of its time BETWEEN turns -- each retry turn is rejected
        # within seconds, then 90s of waiting for the next one -- so Stop
        # nearly always landed between turns, returned early, and the retry
        # loop kept re-submitting every 90s as if the user had never stepped
        # in ("я жал стоп, но состояние не сбросилось"). Stop is the absolute
        # switch for this tab whether or not a turn happens to be in flight at
        # the instant of the click: every background recovery attempt is
        # silenced first, unconditionally.
        had_retry = bool(self.api_retry_timer or self.one_shot_followup_timer)
        self._clear_api_retry_timer()
        self._clear_one_shot_followup_timer()
        # ...and the state those retries were holding goes with them: with
        # nothing left to retry, "limited"/"billing_blocked" would otherwise
        # sit on the status bar forever. The next message the user sends
        # simply tries again and reports whatever is true then.
        if self.conn_state.get("kind") in STOP_RESETS_CONN_STATES:
            self._set_conn_state("connected")
        if not self.turn_pending:
            # Bug fix (2026-10-09), per explicit instruction: "основная модель
            # и все, что ей запущено из инструментов должно полностью
            # прерываться" -- also when the click lands between two turns.
            # No turn is in flight then, but what earlier turns launched may
            # well be: a tool call running as a background operation, a
            # subagent or a background shell inside the engine's own process.
            # Each of those wakes the model up again when it finishes, which
            # from the user's side is "I pressed Stop and she kept going".
            cancelled = REGISTRY.cancel_for_tab(self.tab_id, keep_tools=STOP_KEEPS_TOOLS)
            # Stop is the absolute kill switch: the engine's whole process
            # tree goes, unconditionally -- no asking a registry whether an
            # agent is "supposed" to be running. Whatever earlier turns left
            # behind inside the engine (subagents, background shells, anything
            # they launched) dies with it. The run loop starts a fresh, idle
            # engine afterwards; _stop_killed_idle_engine tells it that this
            # was the user's doing and that no turn is to be started over it.
            killed = 0
            # edition:cut claude-openai engine stop
            if self.client and not self.small_model_active:
                self._stop_killed_idle_engine = True
                killed = self._kill_engine_process_tree("Stop between turns")
                asyncio.create_task(self._force_stop_client())
            # edition:end
            log_event(
                "engine", "user_stop_between_turns", tab_id=self.tab_id, cancelled_retry=had_retry,
                cancelled_operations=cancelled, killed_processes=killed,
            )
            return
        log_event("engine", "user_stop", tab_id=self.tab_id, cancelled_retry=had_retry)
        self.user_stop_requested = True
        if self.small_model_active:
            # No SDK client/query() is involved in this path at all -- the
            # only thing to stop is the background task running
            # resolve_agentic() (in a worker thread) and, via REGISTRY
            # below, any tool call it already dispatched.
            if self._small_model_task is not None:
                self._small_model_task.cancel()
        # edition:cut claude-openai engine stop
        elif self.client:
            # Bug fix (2026-09-15), per explicit instruction: "Кнопка стоп
            # это абсолютный рубильник... Сразу по нажатии" -- Stop must
            # stop EVERYTHING in this tab (dialogue, tasks, agents)
            # immediately on click, not best-effort or after a grace
            # period. The previous design (2026-09-14) tried a soft
            # interrupt() first and only escalated to a hard kill after
            # STOP_ESCALATION_GRACE_S (5s) -- confirmed live, twice now,
            # that soft interrupt() alone routinely doesn't work, so that
            # 5s was just a guaranteed delay before the user got real
            # control back, not a real chance for the polite path to
            # succeed. Goes straight for the hard kill now, with no grace
            # period: _force_stop_client (fires interrupt() AND
            # disconnect() concurrently, immediately, and falls back to a
            # direct OS-process kill if disconnect() itself throws -- see
            # its own docstring for the SDK bug that makes that fallback
            # necessary).
            # The whole process tree, right now and synchronously -- before
            # anything asynchronous below even gets scheduled.
            self._kill_engine_process_tree("Stop during a turn")
            asyncio.create_task(self._force_stop_client())
        # edition:end
        # Idle at once: the run loop only notices the dead engine when its
        # stream breaks, which was seen to take 20-55 s; the status bar and
        # the next message must not wait for that.
        self.turn_pending = False
        log_event("engine", "user_stop_dropped_queued_input", tab_id=self.tab_id, count=dropped_inputs)
        # Bug fix (2026-09-10): confirmed live -- client.interrupt() alone
        # only stops the model's own generation stream. A tool call that
        # already crossed dispatch()'s fast-path window (app/operations.py)
        # became a detached background asyncio.Task in the process-wide
        # REGISTRY, entirely decoupled from this turn/session -- Stop never
        # reached it, so it kept running to completion regardless. This
        # cancels exactly THIS tab's own still-running background
        # operations alongside the interrupt.
        cancelled = REGISTRY.cancel_for_tab(self.tab_id, keep_tools=STOP_KEEPS_TOOLS)
        if cancelled:
            log_event("engine", "user_stop_cancelled_operations", tab_id=self.tab_id, count=cancelled)
    # edition:cut claude-session code no longer reached
    def _reset_after_stop(self) -> None:
        """The run loop's side of a Stop, once the killed engine's stream has
        broken. A message the user sent AFTER the click is already queued
        and is a new instruction: it keeps its turn and runs on the fresh
        engine. Otherwise the tab is simply idle."""
        self._ladder_reset()
        self._dr_reset()
        self._inflight_reset()
        if self.queue:
            log_event("engine", "after_stop_keeping_new_user_input", tab_id=self.tab_id, count=len(self.queue))
            return
        self.turn_pending = False
        self.pending_user_text = None
        self.pending_attachments = []
    def _stopped_by_user(self, what: str, reason: str) -> bool:
        """True after an explicit Stop, until the user's next real message
        (the same latch that halts post-turn checks). A retry turn that was
        already in flight at the moment of the click can still deliver its
        "limit" reply a moment later; without this, that late reply re-armed
        the very retry loop Stop had just cancelled."""
        if self._post_turn_checks_halted:
            log_event("engine", f"{what}_not_scheduled_after_stop", tab_id=self.tab_id, reason=reason)
            return True
        return False
    # edition:end
