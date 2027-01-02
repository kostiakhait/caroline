from __future__ import annotations

import time

from app import limit_pauses, product_role
from app.chat_session_shared import *  # noqa: F401,F403 -- see that module's own header


def _is_pseudo(tab_id: str) -> bool:
    from app import pseudo_tab   # late: pseudo_tab imports the session lazily too

    return pseudo_tab.is_pseudo_tab_id(tab_id)


LOGIN_PROBE_EVERY_S = 30.0   # while a tab waits for the Claude login: how often `claude auth status` is read afresh


class RetryReconnectMixin:
    # --- held while the login is gone (PLAN-AKINAKES-AGENTS section 1a) ----------------------------------------------
    def _login_blocked(self) -> bool:
        # the Claude login, or the SquirrelWisdom sign-in an SW tab on Codex needs for its model key
        return self.conn_state.get("kind") == "not_logged_in" and (
            getattr(self, "engine_kind", "claude") == "claude" or bool(getattr(self, "engine_sw", False)))

    def _login_expired(self, error_text: str) -> bool:
        """The refusal says the sign-in is over, and no sign-in is stored any more: not a token about to be refreshed."""
        from app.failure_classification import LOGIN_EXPIRED_PATTERN
        from app.subscription_mode import _stored_subscription_login

        return (getattr(self, "engine_kind", "claude") == "claude" and bool(LOGIN_EXPIRED_PATTERN.search(error_text))
                and not _stored_subscription_login(self.workspace_dir))

    def _hold_for_login(self, item: dict[str, Any]) -> None:
        if not item.get("text") and not item.get("attachments"):
            return
        held = self.login_blocked_queued_turns
        if any(h.get("text") == item.get("text") for h in held):
            return          # the broken turn and its own replay are one message
        held.append(item)
        log_event("engine", "turn_held_for_login", tab_id=self.tab_id, count=len(held), is_real_user=item.get("is_real_user"))

    def _hold_broken_turn_for_login(self) -> None:
        """The turn that just came back "Not logged in": kept with its attachments, not thrown away."""
        self._hold_for_login({
            "text": self.pending_user_text, "attachments": list(self.pending_attachments or []),
            "is_real_user": bool(getattr(self, "pending_is_real_user", False)), "is_voice": bool(self.turn_is_voice),
            "pending_text": None, "suppress_narration": bool(getattr(self, "current_turn_suppress_narration", False)),
        })

    async def _check_login_restored(self, force: bool = False) -> bool:
        """Watchdog tick (and a new message while held): reads the login afresh at most every LOGIN_PROBE_EVERY_S; when
        it works again, resumes by itself. Returns True when it resumed."""
        if not self._login_blocked() or self._login_probe_running:
            return False
        now = time.monotonic()
        if not force and now - self._login_probe_at < LOGIN_PROBE_EVERY_S:
            return False
        self._login_probe_at = now
        self._login_probe_running = True
        try:
            if getattr(self, "engine_sw", False):
                # an SW tab on Codex waits for its model key (a SquirrelWisdom session), not for a Claude login
                from app.model_key_provisioning import get_model_provider_key
                source = "sw" if await get_model_provider_key() else "none"
            else:
                from app.subscription_mode import invalidate_claude_auth_status, resolve_mode
                invalidate_claude_auth_status()    # a login done anywhere (Settings, a terminal) is seen, not a cached "no"
                source = (await resolve_mode(self.workspace_dir, self.tab_id)).chat_source
        except Exception as exc:  # noqa: BLE001 -- a probe that fails is tried again next time
            log_event("engine", "login_probe_failed", tab_id=self.tab_id, error=str(exc))
            return False
        finally:
            self._login_probe_running = False
        if source == "none" or not self._login_blocked():
            return False
        await self._resume_after_login(source)
        return True

    async def _resume_after_login(self, chat_source: str) -> None:
        held = self.login_blocked_queued_turns
        self.login_blocked_queued_turns = []
        log_event("engine", "login_restored_resuming", tab_id=self.tab_id, chat_source=chat_source, held=len(held))
        # "restarting" until the first resumed turn's result says "connected"; with nothing held there is no such result
        if held:
            await self._apply_conn_state("restarting", "Signed in again -- resuming…")
        else:
            await self._apply_conn_state("connected")
        if self.client:
            # A fresh CLI process reads the new login. The broken turn is among the held ones, so it is not pending here
            # any more (the end of the old process would replay it, and it would be done twice), and the old process is
            # closed first (it would take the first message of the queue with it).
            self.turn_pending = False
            self.pending_user_text, self.pending_attachments = None, []
            await self._safe_disconnect(self.client)
        for item in held:
            self.submit(**item)

    def _clear_api_retry_timer(self, clear_persisted: bool = True) -> None:
        """`clear_persisted=False` only from dispose(): a retry timer
        cancelled because the PROCESS is tearing down (app closing,
        restarting) must stay recorded on disk -- see durability.py's own
        "pending API retry" section for the 2026-10-12 incident this
        covers. Every other caller (Stop, an engine switch, a genuine
        recovery, or _fire() itself once it has actually injected the
        nudge) means the retry is genuinely no longer owed, so the default
        clears the durability file too -- callers never have to remember
        to do it themselves."""
        if self.api_retry_timer:
            self.api_retry_timer.cancel()
            self.api_retry_timer = None
        if clear_persisted:
            clear_pending_api_retry(self.workspace_dir, self.tab_id)
    # edition:cut claude-session code no longer reached
    def _wait_for_limit(self, reason: str, fire: Any) -> Any:
        """The end of a limit is one pause for everybody on the same account (app/limit_pauses.py): this session waits in its
        queue and does not ask by itself. A task's or an agent's session does not wait at all: its card does. Returns what
        stands in the retry timer's place, or None when the session keeps its own timer (another failure; no loop here)."""
        if not limit_pauses.active() or not limit_pauses.is_limit(reason):
            return None
        from app import task_model

        if not task_model.enabled(self.tab_id):
            return None
        mode = limit_pauses.mode_of(self)
        limit_pauses.hit(mode, self.tab_id, reason, str(self.conn_state.get("reason") or ""))      # said on the status bar only, never in the chat
        if task_model.card_of_tab(self.tab_id) is not None:
            from app import task_executors

            task_executors.on_limit(self.tab_id)
        return limit_pauses.LimitWait(mode, self.tab_id, fire, dialogue=not _is_pseudo(self.tab_id))

    def _wait_over(self) -> None:
        """The wait is no part of the turn: the clocks of the hang check start anew with what goes out now."""
        now = time.monotonic()
        self.last_activity = now
        if self.turn_pending:
            self.turn_pending_since = now
        monitor = getattr(self, "_process_activity_monitor", None)
        if monitor is not None:
            monitor.restart_clock()

    def _redo_turn_after_image_removed(self) -> None:
        """The API dropped an image of the conversation and the CLI answered with that instead of a reply: the turn is done again
        right away (the image is no longer there). Once per ten minutes, so a turn that keeps failing cannot loop."""
        now = time.monotonic()
        if now - getattr(self, "_image_redo_at", -1e9) < 600:
            log_event("engine", "image_removed_redo_skipped", tab_id=self.tab_id)
            return
        self._image_redo_at = now
        is_voice = self.turn_is_voice
        log_event("engine", "image_removed_redo", tab_id=self.tab_id)
        self.inject_own_note(
            "[Internal: your previous reply was lost -- the API could not process an image in the conversation and removed it. "
            "Do that turn again now.] "
            f"{CONTINUE_OR_SILENT_NUDGE_TEMPLATE.format(language=current_language_name(self.tab_id))}",
            is_voice=is_voice,
        )

    def _schedule_api_retry(self, reason: str, is_voice: bool) -> None:
        if self._stopped_by_user("api_retry", reason):
            return
        if not product_role.self_resume_applies(self.tab_id):
            log_event("engine", "api_retry_not_armed_here", tab_id=self.tab_id, reason=reason)
            return
        if self.api_retry_timer:
            log_event("engine", "api_retry_already_pending", tab_id=self.tab_id, reason=reason)
            return
        log_event("engine", "api_retry_scheduled", tab_id=self.tab_id, reason=reason, delay_ms=API_RETRY_INTERVAL_MS)
        # Per explicit instruction (2026-10-12): survives a full app restart --
        # see durability.py's own "pending API retry" section for the real
        # incident this closes. Cleared by _clear_api_retry_timer (every
        # caller of that except dispose()) or right below once this _fire()
        # has actually injected the nudge.
        save_pending_api_retry(self.workspace_dir, self.tab_id, reason, is_voice)

        def _fire() -> None:
            self.api_retry_timer = None
            if self.ended:
                return
            log_event("engine", "api_retry_firing", tab_id=self.tab_id, reason=reason)
            self._wait_over()
            # Bug fix (2026-09-11): confirmed live -- this used to call
            # submit() directly, bypassing inject_proactive() (the only
            # thing that sends proactive_turn_queued, which re-arms
            # chat.js's busy lamp/heartbeat) -- so from the moment a
            # rate-limit hit to whenever the retry's own first assistant
            # message happened to trigger chat.js's lazy fallback, there
            # was no "working" indication at all. Also reuses
            # CONTINUE_OR_SILENT_NUDGE_TEMPLATE now (language-aware,
            # [[NO_UPDATE]]-aware) instead of bespoke text with neither.
            clear_pending_api_retry(self.workspace_dir, self.tab_id)
            self.inject_own_note(
                "[Internal: automatic recheck after an API/subscription limit blocked a previous turn.] "
                f"{CONTINUE_OR_SILENT_NUDGE_TEMPLATE.format(language=current_language_name(self.tab_id))}",
                is_voice,
            )

        self.api_retry_timer = self._wait_for_limit(reason, _fire) or asyncio.get_event_loop().call_later(API_RETRY_INTERVAL_MS / 1000, _fire)
    # edition:end
    # edition:cut claude-session code no longer reached
    def _schedule_one_shot_followup_check(self, reason: str, is_voice: bool) -> None:
        """Per explicit instruction (2026-09-11): distinguishes "the
        operation never even started" (a genuine rejection -- no balance,
        or an in-flight rate-limit rejection -- see _schedule_api_retry) from
        "the operation genuinely completed" (a real AssistantMessage came
        through -- e.g. the CC CLI's own "you've hit your session limit"
        reply -- the turn is over, just concluded by reporting a cap). Both
        cases retry forever, flat interval, same as every other retry in
        this codebase (RESTART_BACKOFF_MS, MCP_RECONNECT_INTERVAL_MS,
        api_retry_timer) -- the only real difference is HOW each retry is
        delivered: _schedule_api_retry resubmits the same still-pending
        turn (nothing happened yet), this one injects a fresh follow-up
        check (the turn already completed once).

        Bug fix (2026-09-22), per explicit instruction, after a real
        incident: a 2026-09-14 change (since reverted -- see git history)
        made this give up permanently after exactly one retry per "cap
        episode" (one_shot_followup_used_for_limit), reasoning that
        _schedule_api_retry's own forever-retry had once fired for hours
        after a task was already genuinely finished. That reasoning doesn't
        apply here: this branch only ever fires when the model's own reply
        JUST reported a real, current usage cap -- there is no ambiguity to
        protect against, and confirmed live, giving up after one attempt
        left a real, still-pending task abandoned for 6+ hours after the
        cap had long since reset, with nothing to resume it. Every firing
        that ALSO concludes by reporting the same still-active cap goes
        through the SAME cc_cli_limit_message handler again, which calls
        this method again -- and now simply re-arms, exactly like every
        other flat retry in this codebase, until a real answer (anything
        other than another cap report) comes through."""
        if self._stopped_by_user("one_shot_followup", reason):
            return
        if not product_role.self_resume_applies(self.tab_id):
            log_event("engine", "one_shot_followup_not_armed_here", tab_id=self.tab_id, reason=reason)
            return
        if self.one_shot_followup_timer:
            log_event("engine", "one_shot_followup_already_pending", tab_id=self.tab_id, reason=reason)
            return
        log_event(
            "engine", "one_shot_followup_scheduled", tab_id=self.tab_id, reason=reason,
            delay_ms=ONE_SHOT_FOLLOWUP_CHECK_DELAY_MS,
        )
        # Per explicit instruction (2026-10-12): same restart-survival fix as
        # _schedule_api_retry's own save_pending_api_retry -- see
        # durability.py's own "pending API retry" section.
        save_pending_one_shot_followup(self.workspace_dir, self.tab_id, reason, is_voice)

        def _fire() -> None:
            self.one_shot_followup_timer = None
            if self.ended:
                return
            log_event("engine", "one_shot_followup_firing", tab_id=self.tab_id, reason=reason)
            self._wait_over()
            clear_pending_one_shot_followup(self.workspace_dir, self.tab_id)
            # The follow-up is a continue-or-silent check like the post-turn one: the work its reply does is checked again when
            # it ends. Without this the turn that took the task up after the cap was neither a real user turn nor a check reply,
            # and when it stopped half way (a summary instead of the next step) nothing pushed it on (2026-12-25, live, tab 2:
            # «Люди Байкала» stood 12 minutes until the owner wrote «Продолжай»).
            self._awaiting_post_turn_check_reply = True
            self.inject_own_note(
                f"[Internal: automatic follow-up check -- your previous turn concluded by reporting a usage cap, "
                f"and this check fires again every 90s until a real reply gets through. The user has not said "
                f"anything new and is not waiting on a repeated confirmation -- if you already told them about "
                f"finished work in an earlier reply and nothing has changed since, do NOT restate, re-confirm, "
                f"or apologize about it again, even briefly; reply with exactly [[NO_UPDATE]] instead.] "
                f"{CONTINUE_OR_SILENT_NUDGE_TEMPLATE.format(language=current_language_name(self.tab_id))}",
                is_voice,
            )
            # No rescheduling here -- if the cap is still active, the model's
            # own reply reports it again, which routes back through the
            # cc_cli_limit_message handler and calls this method fresh. That
            # IS the retry loop now, same shape as every other flat retry.

        self.one_shot_followup_timer = self._wait_for_limit(reason, _fire) or asyncio.get_event_loop().call_later(ONE_SHOT_FOLLOWUP_CHECK_DELAY_MS / 1000, _fire)
    # edition:end
    def _clear_one_shot_followup_timer(self, clear_persisted: bool = True) -> None:
        """Same `clear_persisted=False`-only-from-dispose() reasoning as
        _clear_api_retry_timer's own docstring."""
        if self.one_shot_followup_timer:
            self.one_shot_followup_timer.cancel()
            self.one_shot_followup_timer = None
        if clear_persisted:
            clear_pending_one_shot_followup(self.workspace_dir, self.tab_id)
    def _clear_mcp_reconnect_timers(self) -> None:
        for t in self.mcp_reconnect_timers.values():
            t.cancel()
        self.mcp_reconnect_timers.clear()
    # edition:cut claude client mcp reconnect
    def _schedule_mcp_reconnect(self, client: AgentEngine, name: str, attempt: int = 0) -> None:
        """Keeps retrying client.reconnect_mcp_server(name) on a FLAT
        interval until it succeeds -- so a server that's down for a
        moment (its target not up yet, a transient launch race) comes
        back on its own instead of staying unavailable for the rest of
        the session, and WITHOUT tearing down the whole session (a
        single unrelated server being down previously produced an
        infinite restart-then-fail loop -- see the 'init' handling below).
        Flat, not exponential, per the same standing instruction as the
        restart budget's own RESTART_BACKOFF_MS (never gives up, no
        ceiling, no growing delay) -- the original TS ported this as
        exponential-with-a-cap; deliberately not followed here.

        Bound to the specific `client` instance active when the failure
        was reported: if that's no longer self.client by the time a retry
        fires (session restarted for an unrelated reason, or ended), the
        retry loop for it is abandoned -- the new session's own init
        handling will report and schedule fresh retries if still down."""
        if name in self.mcp_reconnect_timers:
            return  # already retrying this one

        def _fire() -> None:
            self.mcp_reconnect_timers.pop(name, None)
            if self.ended or self.client is not client:
                return  # superseded by a full session restart
            asyncio.create_task(self._do_mcp_reconnect(client, name, attempt))

        loop = asyncio.get_event_loop()
        self.mcp_reconnect_timers[name] = loop.call_later(MCP_RECONNECT_INTERVAL_MS / 1000, _fire)
    async def _do_mcp_reconnect(self, client: AgentEngine, name: str, attempt: int) -> None:
        try:
            await client.reconnect_mcp_server(name)
            log_event("engine", "mcp_server_reconnected", tab_id=self.tab_id, server=name, attempt=attempt)
        except Exception as exc:
            log_event("engine", "mcp_server_reconnect_failed", tab_id=self.tab_id, server=name, attempt=attempt, retry_in_ms=MCP_RECONNECT_INTERVAL_MS, error=str(exc))
            self._schedule_mcp_reconnect(client, name, attempt + 1)
    # edition:end
    # edition:cut claude-session code no longer reached
    def _handle_balance_exhausted(self) -> str:
        """Own-Anthropic credits/quota ran out. Nothing to fall back to and
        no top-up we can drive (it's the user's own Anthropic billing) --
        just surface it and let _schedule_api_retry keep probing."""
        log_event("engine", "balance_exhausted", tab_id=self.tab_id)
        return BALANCE_EXHAUSTED_MESSAGE
    def _handle_rate_limit_rejected(self, source: str, info: dict[str, Any]) -> None:
        resets_at = info.get("resets_at")
        # Bug fix (2026-09-10): confirmed live this produced a bogus 1970
        # date ("Resets: 1970-01-21T..."). The SDK's own RateLimitInfo
        # docs just say "Unix timestamp" (ambiguous on paper), but
        # dividing by 1000 landed ~20 days after the epoch -- resets_at is
        # already in SECONDS (the standard meaning of "Unix timestamp",
        # and what datetime.fromtimestamp() itself expects), not
        # milliseconds. No division.
        reset_text = f" Resets: {datetime.fromtimestamp(resets_at).isoformat()}." if resets_at else ""
        type_text = f" ({info.get('rate_limit_type')})" if info.get("rate_limit_type") else ""
        text = f"Hit the Claude usage limit{type_text}.{reset_text} Retrying automatically."
        log_event("engine", "rate_limit_rejected", tab_id=self.tab_id, source=source)
        self._set_conn_state("limited", text)
        self._schedule_api_retry(f"rate_limit_rejected:{source}", self.turn_is_voice)
    # edition:end
