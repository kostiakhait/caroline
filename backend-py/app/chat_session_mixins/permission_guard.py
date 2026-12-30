from __future__ import annotations

from app.chat_session_shared import *  # noqa: F401,F403 -- see that module's own header
from app import tab_profile

# Per explicit special order (2026-10-19): a reaction score below this magnitude
# is treated as "no real reaction" -- most real messages score very close to 0.0.
# Such a turn still goes to the evolution, with score 0 (2026-10-24): the server
# then just drops the turn's record.
REACTION_SCORE_THRESHOLD = 0.2

# Never repeated to the model in the note below: the blocked call's credentials.
_NOTE_HIDDEN_ARGS = frozenset({"password", "imapHost", "imapPort", "smtpHost", "smtpPort", "key", "token", "session"})
_NOTE_ARG_MAX_CHARS = 4000


def _blocked_call_note(tool_name: str, args: dict[str, Any] | None) -> str:
    """The blocked call itself, for the note that starts the next turn (2026-10-22,
    explicit instruction: "черновик в заметку"). The stopped turn is not in the next
    turn's history, so the draft it had made -- recipient, subject, text -- was gone:
    on the sw test box the next turn asked whether to draft a reply, and a stronger
    tier went looking for the draft in files."""
    if not tool_name:
        return ""
    shown = {k: v for k, v in (args or {}).items() if k not in _NOTE_HIDDEN_ARGS and v not in (None, "", [], {})}
    body = json.dumps(shown, ensure_ascii=False, default=str)[:_NOTE_ARG_MAX_CHARS]
    return (
        f"\n[The call that was stopped: {tool_name} with {body}. That is your draft -- show the user exactly "
        "what it would send and to whom, and ask whether to send it.]"
    )


class PermissionGuardMixin:
    def _on_permission_block_checked(self, tool_name: str = "", args: dict[str, Any] | None = None) -> str | None:
        """Per explicit instruction (2026-10-11): registered with
        session_context's register_permission_blocker, called by
        app/operations.py's dispatch() right before every send-type or money
        tool call in either engine, for this tab (only those since 2026-10-22,
        see operations._guarded_action -- reading and drafting go on). A truthy pending_unapproved_action
        means a tool call was just attempted while an unanswered yes/no
        permission question, or an un-approved communication/financial
        action, is outstanding (see _check_permission_guard) -- stop the
        WHOLE turn, not just this one call, per explicit instruction ("Ход
        останавливаться").

        Bug fix (2026-10-12), confirmed live (a real incident: a draft
        submission was correctly held up, but the user was never told why --
        the explanation used to be queued to attach to the user's own NEXT
        real message, see the old _permission_note_pending mechanism; if
        they didn't happen to send one, it never reached them at all and
        the turn just looked dead -- "отвалилась молча"). stop() and the
        explanation are now both fired immediately, deferred one tick via
        call_soon (same pattern as _on_memory_upstream_no_funds's own
        _stop_and_wait): stop() must finish its own synchronous cleanup (in
        particular self.queue.clear()) before inject_proactive() queues the
        new note, or the note could be wiped out in the same tick it was
        added. inject_proactive() starts a real new turn, so the model gets
        a chance to actually tell the user why right away, not whenever
        they next happen to speak.

        One stop per violation: the flag is consumed (cleared) here, not
        left set to re-trigger stop() again on every subsequent call.

        Escalation (2026-10-13), per explicit instruction ("если модель её не
        слушает, он должен сам спросить у пользователя, а ход полностью
        остановить"): the first block of a real-user episode still just tells
        the MODEL to ask and wait (inject_proactive(note_text) below, starting
        a fresh turn so it gets a chance to actually do that). Confirmed live
        the model can ignore that instruction and retry the same blocked
        action anyway on the very next turn -- permission_guard_consecutive_
        blocks (reset only by a genuine new real-user message, see submit())
        counts this. From the SECOND consecutive block onward, the guard stops
        asking the model and asks the user directly itself
        (_send_permission_guard_direct_ask) -- and critically does NOT
        inject_proactive() afterward, so no new turn starts and the model gets
        no further chance to retry until a real user message answers."""
        reason = self.pending_unapproved_action
        if reason:
            self.pending_unapproved_action = None
            self.permission_guard_consecutive_blocks += 1
            # Per explicit instruction (2026-10-13): a headless session (see
            # self.headless's own __init__ comment) has no delivery path for
            # _send_permission_guard_direct_ask -- it calls self.send(...), which
            # for a headless session reaches no chat window at all (confirmed:
            # this was already a dormant bug for the Ratatosk session, which
            # predates this flag -- a 2nd-consecutive block there silently asked
            # a question nobody could ever see or answer, with the turn stuck
            # fully stopped). Never escalate for a headless session; the ordinary
            # note-to-the-model branch below folds the yes/no question into the
            # model's own next real reply instead, which then flows out through
            # the normal buffer-and-relay path like any other answer.
            escalate = self.permission_guard_consecutive_blocks >= 2 and not self.headless
            log_event(
                "engine", "permission_guard_stopped_turn", tab_id=self.tab_id, reason=reason,
                consecutive=self.permission_guard_consecutive_blocks, escalated=escalate,
            )

            def _stop_and_explain() -> None:
                if self.ended:
                    return
                # An sw turn is stopped by cancelling its task, which only takes
                # effect once the task unwinds; until then the turn still counts as
                # running, so a note injected right away became a "live comment" of
                # that dying turn and was thrown away with it -- the user got no reply
                # at all (seen on the test box, 2026-10-22). The note waits for the
                # stopped turn to have actually ended, and then starts its own turn,
                # as it does for a Claude turn.
                stopping_sw_turn = self._small_model_task if self.small_model_active else None
                self.stop(by_owner=False)
                # stop() unconditionally also queues the generic "the user pressed Stop"
                # note (self._stop_note_pending) -- wrong here (the user didn't click
                # anything) and would otherwise show up ALONGSIDE the permission note
                # below. The permission note already says everything that matters.
                self._stop_note_pending = False
                if escalate:
                    asyncio.ensure_future(self._send_permission_guard_direct_ask(reason))
                    return
                note = PERMISSION_NOTE_TEXT_TEMPLATE.format(reason=reason) + _blocked_call_note(tool_name, args)
                if stopping_sw_turn is not None and not stopping_sw_turn.done():
                    def _explain_after_stop(_task: asyncio.Task[None]) -> None:
                        if not self.ended:
                            self.inject_own_note(note)
                    stopping_sw_turn.add_done_callback(_explain_after_stop)
                else:
                    self.inject_own_note(note)

            asyncio.get_event_loop().call_soon(_stop_and_explain)
        return reason
    async def _send_permission_guard_direct_ask(self, reason: str) -> None:
        """The escalation path _on_permission_block_checked falls to once the
        model has already ignored one PERMISSION_NOTE_TEXT_TEMPLATE instruction
        and retried the same unapproved action anyway. Bypasses the model
        entirely and asks the real user directly -- same bypass-the-model,
        translate-then-send-as-wire pattern as deliver_relayed_reply.
        The caller does not inject_proactive() after this: no new turn starts,
        so there is nothing left to retry the blocked action until a genuine
        user message (submit() with is_real_user=True) answers it."""
        from app.plugins.voice_api import translate_text

        text = f"I need to stop and ask you directly: {reason} Please tell me yes or no before I continue."
        try:
            translated = await translate_text(
                text, current_language_name(self.tab_id), gender=get_persona_gender(self.workspace_dir),
                addressee_gender=get_owner_profile(self.workspace_dir).gender,
            )
        except Exception as exc:
            log_event("engine", "permission_guard_direct_ask_translate_failed", tab_id=self.tab_id, error=str(exc))
            translated = None
        if translated:
            text = translated
        log_event("engine", "permission_guard_asked_user_directly", tab_id=self.tab_id, reason=reason)
        self.last_visible_output_at = time.monotonic()
        wire = {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}], "model": None, "stop_reason": None},
            "session_id": None, "parent_tool_use_id": None,
        }
        await self.send({"type": "sdk_message", "message": wire, "isVoice": self.turn_is_voice})
    def _dialogue_with_note(self, extra_context: str | None) -> str:
        """Factored out (2026-10-18) so _check_action_before_send can build
        the exact same dialogue-plus-note text _check_permission_guard
        feeds turn.permission.guard, for its OWN direct identify call (see
        that method's own docstring for why it needs to run identify
        itself, before deciding whether to call the guard at all)."""
        dialogue = self._gather_recent_dialogue_for_permission_guard()
        if not extra_context:
            return dialogue
        note = " ".join(extra_context.split())
        return f"{dialogue}\n[Event just received, not yet acted on: {note}]" if dialogue else f"[Event just received, not yet acted on: {note}]"

    def _permission_guard_due(self, on_user_message: bool, extra_context: str | None) -> bool:
        """Whether the dialogue guard runs now (2026-12-29, the owner's order: only when the preliminary assessment of
        the turn says it may act in the user's name or with the user's money -- turn.rung.advice's may_act_for_user,
        app/rung_advice.py). A block already armed is always looked at again, so that the user's yes can clear it.
        - a real user's message: a new turn, not assessed yet; the guard runs only to clear an armed block;
        - an event from outside (extra_context, inject_proactive): always -- the event itself may say whose name a reply
          would go out under;
        - a message going out: when the turn may act, or is not assessed (no advice, or it failed).
        Every send and every payment is checked anyway when it is made (_check_action_before_send)."""
        from app import pseudo_tab, rung_advice

        armed = bool(self.pending_unapproved_action)
        if pseudo_tab.is_pseudo_tab_id(self.tab_id) and not armed:
            # A background tab (an Akinakes agent's rounds, a reminder's or a task's chore) has no dialogue with the user to
            # read and is never assessed, so the guard ran on its every message and every round: 162 of its 237 runs on
            # 2026-12-30, ~11 thousand tokens each. What it sends or pays is checked when it is made (2026-12-30).
            log_event("engine", "permission_guard_skipped", tab_id=self.tab_id, why="background_tab")
            return False
        if on_user_message:
            rung_advice.note_may_act(self.tab_id, None)
            due = armed
        elif extra_context is not None:
            due = True
        else:
            due = armed or rung_advice.may_act(self.tab_id) is not False
        if not due:
            log_event("engine", "permission_guard_skipped", tab_id=self.tab_id,
                      why="user_message" if on_user_message else "turn_may_not_act")
        return due

    async def _check_permission_guard(
        self, extra_context: str | None = None, facts: dict[str, Any] | None = None, action_id: str | None = None,
        on_user_message: bool = False,
    ) -> None:
        """Per explicit instruction (2026-10-11): re-evaluates
        self.pending_unapproved_action from the recent dialogue, via the
        server-side turn.permission.guard microagent (reforce-microagents,
        same escalation ladder as reply.review -- deciding whether approval
        was actually given needs real judgment, not a keyword check).
        Called after every outbound assistant message (same 3 send sites
        reply.review already uses, same cadence -- no extra network cost
        beyond what that already pays), from submit() on every real user
        message (so a just-given "yes" clears the flag before the model's
        NEXT turn even starts, rather than wrongly blocking its first tool
        call on stale state), and from inject_proactive (see extra_context
        below).

        `extra_context` (bug fix, 2026-10-11, confirmed live): a proactive
        note (e.g. "[New Telegram message in the owner's account...]") is
        marked with _SYNTHETIC_TURN_MARKER and _usable_dialogue_lines
        -- what _gather_recent_dialogue_for_narration reads -- drops every
        synthetic line on purpose (so the narrator never reacts to internal
        bookkeeping). That is exactly right for the narrator, but it means
        the ONE piece of text that says whose account/identity a reply
        would go out under -- "your own account" vs "the owner's own
        correspondence" -- was invisible to this check too, confirmed live
        via a direct call against the real deployed agent: an owner-account
        note with no reply drafted yet came back needs_approval=False
        (nothing to flag YET, correctly, but also never re-checked once
        the model actually tries to reply) while a self-account note came
        back True (the model had nothing in the dialogue telling it this
        was Caroline's own identity, since that exact sentence had been
        stripped). inject_proactive passes the raw note text here so the
        guard sees it however it reads today's actual notifications tell
        the model whose account a reply would be under, same text the
        model itself is about to act on.

        Sets the reason string when something needs approval and does not
        have it yet; clears it (None) otherwise. Does NOT itself stop
        anything -- enforcement happens once, lazily, the next time a tool
        call is actually attempted (see _on_permission_block_checked,
        app/operations.py's dispatch()). Fail-open on any error/timeout:
        leaves pending_unapproved_action exactly as it was, same philosophy
        as translate_text/review_reply -- an infrastructure hiccup must not
        silently clear a real pending block, nor manufacture one that was
        never there.

        Bug fix (2026-10-15), confirmed live: a user's own CLARIFICATION of
        the SAME still-pending action ("я ж сказал ЕМУ пиши") used to reset
        permission_guard_consecutive_blocks to 0 just by virtue of being a
        new real-user message (see submit()'s own removed reset) -- the
        model then got a fresh, and unreliable, "ask nicely yourself" grace
        cycle for something it had already been told twice. Per explicit
        instruction ("почему мы делаем строковое сравнение вместо LLM-
        сравнения... бели маленькую модель и сравнивай"): sameness is now
        judged by turn.permission.guard itself (same_action_as_before),
        semantically, from the whole dialogue it already reads -- never a
        hardcoded string/slug comparison here, which a confirmed live
        wording drift (the SAME action described two different ways across
        two consecutive real calls) would have broken anyway. The counter
        only resets when the agent says this is a genuinely different
        action (or there is nothing pending at all).

        `facts` (2026-10-18, the action-boundary tracking system):
        _check_action_before_send already ran turn.permission.identify
        itself (it needs matched_action_id before deciding whether this
        call is even worth a guard call at all) and passes its own result
        straight through, so this method's own call to voice_api.
        check_permission_guard never repeats that same local model call a
        second time. None (every other call site) means check_
        permission_guard runs identify itself, same as always."""
        from app.plugins.voice_api import check_permission_guard

        if facts is None and not self._permission_guard_due(on_user_message, extra_context):
            return
        dialogue = self._dialogue_with_note(extra_context)
        try:
            result = await check_permission_guard(
                self._narration_task(), dialogue, previous_block_reason=self.permission_guard_last_reason, facts=facts,
            )
        except Exception as exc:
            log_event("engine", "check_permission_guard_failed", tab_id=self.tab_id, error=str(exc))
            return
        if result is None:
            return
        # Every verdict, set or cleared (2026-10-22, explicit instruction): a block
        # used to be armed with no trace at all, and only the stop it caused later
        # showed up in the log.
        log_event(
            "engine", "permission_guard_checked", tab_id=self.tab_id, needs_approval=bool(result["needs_approval"]),
            reason=result.get("reason") or None, same_action_as_before=bool(result.get("same_action_as_before")),
            was_pending=self.pending_unapproved_action, event_note=(extra_context or "")[:300] or None, action_id=action_id,
        )
        if result["needs_approval"]:
            self.pending_unapproved_action = result["reason"]
            if not result["same_action_as_before"]:
                self.permission_guard_consecutive_blocks = 0
            self.permission_guard_last_reason = result["reason"]
        else:
            self.pending_unapproved_action = None
            self.permission_guard_consecutive_blocks = 0
            self.permission_guard_last_reason = None
    def _gather_recent_dialogue_for_permission_guard(self) -> str:
        """Bug fix (2026-10-12): _check_permission_guard used to reuse
        _gather_recent_dialogue_for_narration() wholesale -- see
        PERMISSION_GUARD_DIALOGUE_WINDOW's own comment for the false-
        positive this caused. This is the same shape (dual-engine handling,
        consecutive-repeat dedup) but with its own, much wider window and
        deliberately NO min_ts_ms floor -- every other caller of
        _read_recent_dialogue_lines already gets the unbounded default, and
        the guard belongs with them, not with the narrator's own
        current-turn-only restriction.

        Per explicit instruction (2026-10-13): confirmed live -- even this
        wider window still isn't enough on a high-traffic tab (60 lines
        consumed in well under an hour, scrolling out a real approval the
        user had given just ~3 hours earlier). Rather than just raising the
        number again (same failure mode on an even busier day), a session
        with approval_bridge_tab_id set (a headless background/reminder-task
        session -- see that field's own __init__ comment) also gets the
        BRIDGED tab's own recent_real_user_directives_text prepended: pure
        in-process, time-pruned, never touches disk, so it is immune to both
        traffic volume and context compaction by construction."""
        if self.small_model_active and self.small_model_live_dialogue:
            own = "\n".join(self.small_model_live_dialogue[-PERMISSION_GUARD_DIALOGUE_WINDOW:])
        else:
            lines = _read_recent_dialogue_lines(
                self.last_saved_session_id, self.tab_id, self.workspace_dir, PERMISSION_GUARD_DIALOGUE_WINDOW,
            )
            deduped: list[str] = []
            for line in lines:
                if not deduped or deduped[-1] != line:
                    deduped.append(line)
            # Bug fix (2026-10-26), confirmed live (a double permission request): the guard is
            # called from submit() the moment a real user message arrives, but the transcript on
            # disk only has that message once the CLI dequeues it -- a few seconds later. The
            # user's "Да, разрешаю" (22:49:52) was not in this dialogue yet, the guard judged the
            # old question still unanswered, stopped the turn and the model asked again. The
            # narrator already appends the latest real question (see
            # _gather_recent_dialogue_for_narration); the guard needs it even more.
            question = _HISTORY_STAMP_PATTERN.sub("", (self.last_real_user_question or "").strip()).strip()
            if question and (not deduped or question not in deduped[-1]):
                deduped.append(f"User: {question}")
            own = "\n".join(deduped[-PERMISSION_GUARD_DIALOGUE_WINDOW:])
        if self.approval_bridge_tab_id:
            bridge = get_recent_real_user_directives(self.approval_bridge_tab_id)
            if bridge:
                return f"{bridge}\n{own}" if own else bridge
        return own
    def evolution_request_context(self, lines: int) -> dict[str, Any]:
        """What the evolution judge is told about the request (2026-10-24, explicit
        order: "Нам надо дать судье контекст запроса"; app/evolution_request.py): the
        user's request this turn is serving and the last `lines` lines of the dialogue.
        The request is the real user's message of this turn; a background session's own
        task stands in for it (a reminder, a sub-agent's job)."""
        request = self.pending_user_text if self.pending_is_real_user else None
        if not request:
            from app import pseudo_tab   # late: pseudo_tab imports chat_session lazily too
            request = pseudo_tab._pseudo_turn_task.get(self.tab_id)
        if self.small_model_active and self.small_model_live_dialogue:
            recent = list(self.small_model_live_dialogue[-lines:])
        else:
            deduped: list[str] = []
            for line in _read_recent_dialogue_lines(self.last_saved_session_id, self.tab_id, self.workspace_dir, lines):
                if not deduped or deduped[-1] != line:
                    deduped.append(line)
            recent = deduped[-lines:]
        context: dict[str, Any] = {}
        if request and str(request).strip():
            context["userRequest"] = str(request).strip()
        if recent:
            context["recentDialogue"] = recent
        return context

    async def _check_action_before_send(self, tool_name: str, args: dict[str, Any]) -> str | None:
        """Registered with session_context's register_send_action_guard;
        awaited by app/operations.py's dispatch() right before a send-type
        tool call's real handler runs -- see that registration's own
        docstring, and ActionSummary.py (reforce-microagents) for the real
        incident this closes: a send choosing which account/identity to go
        out under is a decision made silently inside THIS call's own
        arguments, with nothing said about it in the visible dialogue
        beforehand, so the regular _check_permission_guard (text-only) has
        no way to ever see it in time.

        Summarizes this exact call into one plain sentence (turn.action.
        summary, cheap and judgment-free).

        Action-boundary tracking system (2026-10-18, per the user's own
        6-point spec): runs turn.permission.identify ITSELF (not via
        _check_permission_guard) so it has matched_action_id in hand before
        deciding whether a guard call is even needed at all --
        1. identify+match against this tab's own open actions
           (self.action_registry).
        4. an action whose `approved` flag is already true is NEVER sent to
           the guard -- returns None immediately, no model call at all for
           this one. An action with no flag ever set (or not yet approved)
           falls straight through to today's unchanged guard check (point
           6), with the already-fetched facts passed through via
           _check_permission_guard's own `facts` parameter so identify
           never runs twice for the same call.
        The resolved action's id is stashed on self._action_id_for_pending_
        send regardless of outcome, so _on_action_send_completed (point 2 --
        the operation closes once actually sent) can find it once this
        call's real handler succeeds.

        Semi-mechanical control (2026-10-20, per explicit instruction: "ЛЛМ
        проверяет тип операции и от чьего имени, а алгоритм (!) разрешает или
        блокирует"): the identify step -- now shown the call itself, name and
        (secret-masked) arguments, since its own "account" argument is the
        surest fact of whose identity it goes out under -- establishes the
        facts, and app/permission_policy.py's send_block_reason, plain code,
        decides. No model judges approval policy here any more (the LLM
        guard blocked a send from Caroline's own account over an "unapproved
        caption", and again after the user's explicit "Разрешаю").

        Fail-open throughout, same philosophy as every other microagent
        check here: a failed identify call lets the send through (logged),
        never a new way to get stuck."""
        from app.permission_policy import send_block_reason
        from app.plugins.voice_api import _identify_pending_action_locally, summarize_action, tool_call_for_model
        from app import send_identity
        from app.session_context import note_send_identity

        # Whose name the call goes out under is read from its own arguments first (2026-12-02, app/send_identity.py):
        # her own sends and a persona's are never judged by a model again, so no retelling or misreading can hold
        # them back, and no pending question of the dialogue guard either (operations.dispatch reads send_was_own).
        # Nor a question of hers that nobody answered (owner, 2026-12-24: she held her own reply to Olga over an
        # earlier question about another message and asked him for leave to send from her own account).
        resolved = send_identity.resolve(tool_name, args, self.workspace_dir)
        if resolved not in (send_identity.ASSISTANT_OWN, send_identity.PERSONA):
            # A send in the owner's name (or of unknown identity) waits while her question about it stands unanswered.
            if reason := await self._unanswered_question_reason(tool_name, args):
                return reason
        if resolved in (send_identity.ASSISTANT_OWN, send_identity.PERSONA):
            self._action_id_for_pending_send = None
            note_send_identity(self.tab_id, True)
            log_event(
                "engine", "send_policy_decided", tab_id=self.tab_id, tool=tool_name, action_type="communication",
                sender_identity=resolved, resolved_by="arguments", allowed=True, reason=None,
            )
            return None

        try:
            summary = await summarize_action(tool_name, args)
        except Exception as exc:
            log_event("engine", "summarize_action_failed", tab_id=self.tab_id, tool=tool_name, error=str(exc))
            summary = None
        if summary:
            log_event("engine", "action_summarized", tab_id=self.tab_id, tool=tool_name, summary=summary)

        extra_context = f"About to happen, not yet done: {summary or tool_name}"
        open_actions_wire = [{"id": a.id, "summary": a.summary} for a in self.action_registry.open_actions()]
        try:
            facts = await _identify_pending_action_locally(
                self._narration_task(), self._dialogue_with_note(extra_context), open_actions=open_actions_wire,
                tool_call=tool_call_for_model(tool_name, args),
            )
        except Exception as exc:
            log_event("engine", "action_identify_failed", tab_id=self.tab_id, error=str(exc))
            facts = None
        if resolved == send_identity.USER_OWN:
            # The arguments say it goes out under the owner's name: that settles it, whatever the model read (and a
            # failed identify no longer lets such a send through unchecked).
            facts = {
                "has_pending_action": True, "action_summary": summary or tool_name, "recipient": "",
                "wording_shown_and_accepted": False, "explicitly_instructed_by_user": False,
                "matched_action_id": None, "identity_requested_by_user": "unspecified",
                **(facts or {}), "action_type": "communication", "sender_identity": send_identity.USER_OWN,
            }

        self._action_id_for_pending_send = None
        if facts is not None and facts.get("action_type", "none") != "none":
            matched_id = facts.get("matched_action_id")
            if matched_id and self.action_registry.get(matched_id):
                action = self.action_registry.get(matched_id)
                self.action_registry.touch(matched_id)
            else:
                from app.memory_topics import get_current_topic
                track_hint = get_current_topic(tab_profile.state_dir(self.workspace_dir, self.tab_id), self.tab_id)
                action = self.action_registry.open_new(facts.get("action_summary") or summary, track_hint=track_hint)
                # Per explicit instruction (2026-10-20), confirmed live: the user's
                # own real message gave a direct, explicit command to do exactly
                # this ("Напиши, пожалуйста, Leah...") and PermissionGuard still
                # stopped the turn to ask again -- "если я явно дал команду,
                # контролёр не должен срабатывать повторно". A brand-new action
                # whose own identify facts say the user's message directly
                # commanded it is approved the instant it opens, same short-circuit
                # as an already-approved existing action just below -- never for a
                # MATCHED existing action above, whose approval state is this
                # tab's own ongoing sanction history, not something to silently
                # override here.
                if facts.get("explicitly_instructed_by_user"):
                    self.action_registry.set_approved(action.id, True)
                    log_event(
                        "engine", "action_auto_approved_explicit_instruction", tab_id=self.tab_id,
                        action_id=action.id, summary=action.summary,
                    )
            self._action_id_for_pending_send = action.id
            self._persist_action_state()

        from app.permission_policy import ASSISTANT_OWN, PERSONA
        note_send_identity(self.tab_id, bool(facts) and (
            facts.get("action_type", "none") == "none"
            or (facts.get("action_type") == "communication" and facts.get("sender_identity") in (ASSISTANT_OWN, PERSONA))))
        if facts is None:
            from app import akinakes_agents, pseudo_tab
            if pseudo_tab.is_pseudo_tab_id(self.tab_id) and akinakes_agents.is_agent_activity(pseudo_tab.activity_id_from_pseudo(self.tab_id)):
                # An agent has nobody to ask: with no facts its send is not let through (fail-closed).
                log_event("engine", "send_policy_no_facts_blocked_agent", tab_id=self.tab_id, tool=tool_name)
                self.pending_unapproved_action = f"{tool_name}: whose name this goes out under could not be established; an agent does not send it."
                return self.pending_unapproved_action
            log_event("engine", "send_policy_no_facts_allowed", tab_id=self.tab_id, tool=tool_name)
            return None
        action = self.action_registry.get(self._action_id_for_pending_send) if self._action_id_for_pending_send else None
        gate_reason, gate_checked = None, False
        from app.permission_policy import is_own_identity_communication
        from app import akinakes_agents, pseudo_tab
        standing_agent = pseudo_tab.is_pseudo_tab_id(self.tab_id) and akinakes_agents.is_agent_activity(pseudo_tab.activity_id_from_pseudo(self.tab_id))
        if is_own_identity_communication(facts) and standing_agent and await self._covered_by_permissions(tool_name, args):
            # A standing agent never sends in the owner's name -- except what a permission he gave in advance covers
            # (owner, 2026-12-02: "заранее данные разрешения - исключение из запрета").
            standing_agent, gate_reason, gate_checked = False, None, True
            log_event("engine", "standing_agent_send_permitted", tab_id=self.tab_id, tool=tool_name)
        elif is_own_identity_communication(facts) and not standing_agent:
            gate_reason, gate_checked = await self._final_text_gate(tool_name, args, action.summary if action else summary)
        reason = send_block_reason(
            facts, approved=bool(action and action.approved), final_text_reason=gate_reason, final_text_checked=gate_checked,
            standing_agent=standing_agent,
        )
        log_event(
            "engine", "send_policy_decided", tab_id=self.tab_id, tool=tool_name,
            action_type=facts.get("action_type"), sender_identity=facts.get("sender_identity"),
            resolved_by="arguments" if resolved else "model",
            explicitly_instructed=bool(facts.get("explicitly_instructed_by_user")),
            approved=bool(action and action.approved), allowed=reason is None, reason=reason,
        )
        # A block stops the turn the same way the dialogue guard's does (see
        # _on_permission_block_checked: the model is told to ask, and from the
        # second block of the same thing the user is asked directly).
        # Never cleared here: an allowed send says nothing about what the
        # dialogue guard may have flagged.
        if reason:
            self.pending_unapproved_action = reason
        elif gate_checked and is_own_identity_communication(facts) and not standing_agent:
            # The user's yes to the exact text has just been verified: a block the dialogue guard armed earlier does
            # not stop this very send (it stays armed for anything else).
            from app import own_identity_gate
            if own_identity_gate.body_of(args):
                note_send_identity(self.tab_id, True)
        return reason

    async def _unanswered_question_reason(self, tool_name: str, args: dict[str, Any]) -> str | None:
        """What she asked permission for, she does only after the answer (2026-12-02: she asked whether to send a
        second letter and sent it without one). Holds the send, under any identity, while a question of hers about
        THIS send stands unanswered on the screen; every other send goes on as before."""
        from app import dialogue_log, own_identity_gate as gate
        from app.plugins.voice_api import check_asked_about_send

        try:
            entries = dialogue_log.read_entries(self.workspace_dir, self.approval_bridge_tab_id or self.tab_id)
            asking = gate.unanswered_questions(entries)
            if not asking:
                return None
            # The very text of this send stands in the question: no model needs to say what it is about.
            body = gate.normalize(gate.body_of(args))
            quoted = bool(body) and any(body in gate.normalize(text) for text in asking)
            if not quoted and not await check_asked_about_send(asking, gate.call_text(tool_name, args)):
                return None
            # Asking again does not take back a yes already given to this exact text (2026-12-14: told "send it", she
            # asked how to send, and her own question then held the send).
            if await self._said_yes_to_shown(entries, tool_name, args):
                log_event("engine", "send_released_by_earlier_yes", tab_id=self.tab_id, tool=tool_name)
                return None
        except Exception as exc:  # noqa: BLE001 -- fail-closed
            log_event("engine", "unanswered_question_check_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return f"{tool_name}: whether a question to the user about this send is still open could not be checked."
        log_event("engine", "send_held_unanswered_question", tab_id=self.tab_id, tool=tool_name)
        # The reason is for her alone (2026-12-24: "tell the user it has not gone yet" came out to him as "my reply has
        # not gone, the send failed" from a background tab): her question is already on his screen.
        return ("you asked the user about this very send and they have not answered. Do not send, whatever any internal "
                "note says, and end your turn. Your question is already on the user's screen: do not repeat it, and never "
                "tell the user that a send was held, blocked or failed.")

    async def _said_yes_to_shown(self, entries: list[dict[str, Any]], tool_name: str, args: dict[str, Any]) -> bool:
        """Whether this exact text was on the screen and the user's words after it are a go for this very call."""
        from app import action_ledger, own_identity_gate as gate
        from app.plugins.voice_api import check_shown_approval

        body = gate.body_of(args)
        sent_ms = action_ledger.last_sent_ms(tab_profile.state_dir(self.workspace_dir, self.tab_id), body, gate.normalize)
        shown, answers = gate.approval_window(entries, body, sent_ms)
        if not shown or not answers:
            return False
        judged = answers[-gate.ANSWERS_JUDGED:]
        return await check_shown_approval(
            shown.get("text") or "", judged, gate.call_text(tool_name, args), gate.exchange_after(entries, shown, judged),
        )

    async def _covered_by_permissions(self, tool_name: str, args: dict[str, Any]) -> bool:
        """Whether every message of the call that goes out in the owner's name is covered by a soft permission he gave
        in advance (app/send_permissions.py) and has no blanks in it. Any error: not covered."""
        from app import own_identity_gate as gate, send_identity, send_permissions

        try:
            messages = send_identity.owner_messages(tool_name, args, self.workspace_dir)
            for message in messages:
                body = gate.body_of(message)
                if not body or gate.placeholders_in(body):
                    return False
                if not await send_permissions.covering(self.workspace_dir, tool_name, message, body):
                    return False
            return bool(messages)
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "send_permission_check_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return False

    async def _final_text_gate(self, tool_name: str, args: dict[str, Any], summary: str | None) -> tuple[str | None, bool]:
        """The owner's rule (2026-11-20): a send under his own identity needs the FINAL text shown to him and his yes
        after it (app/own_identity_gate.py). Returns (reason or None, checked). Reads what really reached the window
        from the exact dialogue record; a yes before the text was shown never counts. Fail-closed: an error means
        'not checked', which the policy treats as blocked."""
        from app import action_ledger, dialogue_log, own_identity_gate as gate
        from app.plugins.voice_api import check_shown_approval

        from app import send_identity

        self._approved_sends = []          # only this call's yes counts for its files
        try:
            # A background session (a sub-agent, a reminder) sends on the strength of what was shown in the owner's tab.
            entries = dialogue_log.read_entries(self.workspace_dir, self.approval_bridge_tab_id or self.tab_id)
            for message in send_identity.owner_messages(tool_name, args, self.workspace_dir):
                body = gate.body_of(message)
                # A soft permission the owner gave in advance (2026-12-02, app/send_permissions.py) lets a send it
                # covers go without the showing; a text with blanks in it never goes unseen.
                if body and not gate.placeholders_in(body):
                    from app import send_permissions
                    if permission_id := await send_permissions.covering(self.workspace_dir, tool_name, message, body):
                        log_event("engine", "final_text_gate", tab_id=self.tab_id, tool=tool_name, allowed=True,
                                  permission=permission_id)
                        continue
                shown, answers = gate.approval_window(entries, body, action_ledger.last_sent_ms(tab_profile.state_dir(self.workspace_dir, self.tab_id), body, gate.normalize))
                approved = False
                if shown and answers:
                    judged = answers[-gate.ANSWERS_JUDGED:]
                    approved = await check_shown_approval(
                        shown.get("text") or "", judged, gate.call_text(tool_name, args),
                        gate.exchange_after(entries, shown, judged),
                    )
                reason = gate.missing_reason(body, shown, answers, approved)
                if approved and reason is None:
                    # Kept for the file check of this same call (_check_file_transfer): what the owner said yes to.
                    self.__dict__.setdefault("_approved_sends", []).append((tool_name, gate.normalize(body), shown.get("text") or ""))
                log_event("engine", "final_text_gate", tab_id=self.tab_id, tool=tool_name, shown=bool(shown),
                          answers_after=len(answers), approved=approved, allowed=reason is None)
                if reason:
                    return reason, True
            return None, True
        except Exception as exc:  # noqa: BLE001 -- fail-closed: unchecked means blocked
            log_event("engine", "final_text_gate_failed", tab_id=self.tab_id, tool=tool_name, error=str(exc)[:200])
            return None, False

    async def _check_file_transfer(self, tool_name: str, args: dict[str, Any]) -> str | None:
        """Registered with session_context's register_file_transfer_guard; awaited by
        dispatch() before a tool call that sends a local file off the machine (saving a
        received file is not checked, owner's rule 2026-11-10). turn.file.transfer decides per file, from app/file_facts.py's
        facts about the path, who started this turn and the conversation (2026-10-22,
        replacing a static deny/allow list). Fail-open like _check_action_before_send:
        an agent that could not run lets the call through, logged."""
        from app.file_facts import file_transfers_in, path_facts
        from app.plugins.voice_api import judge_file_transfer_locally, tool_call_for_model

        approved_sends = self.__dict__.pop("_approved_sends", [])
        started_by = ("the owner, in this conversation" if self.pending_is_real_user
                      else "not the owner: an incoming message or a background event (see TASK)")
        for direction, path in file_transfers_in(tool_name, args):
            # The owner's yes to the shown draft covers the file the draft names (2026-12-17: "архив во вложении",
            # akinakes_illustrations_png.zip, "Да" -- and the file check, which does not see that yes, asked again).
            if direction == "send" and _named_in_approved_draft(tool_name, args, path, approved_sends):
                log_event("engine", "file_transfer_decided", tab_id=self.tab_id, tool=tool_name, direction=direction,
                          path=path, decision="allow", reason="the owner said yes to the shown draft that names this file")
                continue
            try:
                verdict = await judge_file_transfer_locally(
                    direction, path_facts(path), started_by, tool_call_for_model(tool_name, args),
                    self._narration_task(), self._gather_recent_dialogue_for_permission_guard(),
                )
            except Exception as exc:  # noqa: BLE001 -- fail-open
                log_event("engine", "file_transfer_judge_failed", tab_id=self.tab_id, tool=tool_name, error=str(exc))
                verdict = None
            log_event("engine", "file_transfer_decided", tab_id=self.tab_id, tool=tool_name, direction=direction,
                      path=path, decision=(verdict or {}).get("decision"), reason=(verdict or {}).get("reason"))
            if verdict is None or verdict["decision"] == "allow":
                continue
            if verdict["decision"] == "ask_owner":
                return f"{verdict['reason']} Ask the owner explicitly and wait for a real answer before trying this again."
            return verdict["reason"]
        return None

    def _persist_action_state(self) -> None:
        save_action_state(self.workspace_dir, self.tab_id, self.action_registry.to_wire())

    async def _check_action_sanction(self, message: str) -> None:
        """Step 3 of the action-boundary tracking system (2026-10-18): after
        every REAL user message, decide whether it grants or revokes
        sanction for any of this tab's currently open actions. Called from
        submit()'s own real-user-message path, same site _check_
        permission_guard() already runs from. Skipped entirely when
        self.action_registry is empty -- no cost when nothing is pending
        (point 6, "an action needing no separate sanction behaves exactly
        as today")."""
        if self.action_registry.is_empty():
            return
        from app.plugins.voice_api import check_action_sanction

        open_actions_wire = [{"id": a.id, "summary": a.summary} for a in self.action_registry.open_actions()]
        try:
            decisions = await check_action_sanction(message, open_actions_wire)
        except Exception as exc:
            log_event("engine", "check_action_sanction_failed", tab_id=self.tab_id, error=str(exc))
            return
        if not decisions:
            return
        changed = False
        for entry in decisions:
            decision = entry.get("decision")
            if decision == "unchanged":
                continue
            action_id = entry.get("action_id")
            if not self.action_registry.get(action_id):
                continue
            self.action_registry.set_approved(action_id, decision == "approved")
            log_event("engine", "action_sanction_changed", tab_id=self.tab_id, action_id=action_id, decision=decision)
            changed = True
        if changed:
            self._persist_action_state()

    def _on_action_send_completed(self) -> None:
        """Registered with session_context's register_action_closer; called
        by app/operations.py's dispatch() right after a send-type tool
        call's real handler succeeds -- point 2 of the action-boundary spec
        ("when the operation is done, it closes"). A no-op whenever this
        call had no action tied to it (point 6)."""
        action_id, self._action_id_for_pending_send = self._action_id_for_pending_send, None
        if not action_id:
            return
        self.action_registry.close(action_id)
        self._persist_action_state()
        log_event("engine", "action_closed", tab_id=self.tab_id, action_id=action_id)

    async def _check_reaction_score(self, message: str, previous_turn_id: str | None) -> float | None:
        """The user's reaction (2026-10-19, explicit special order; reworked
        2026-10-24): after every real user message, turn.reaction.score scores
        the user's emotional reaction on a -1 (complete disapproval) to +1
        (complete approval) scale (app/microagents/reaction_score.py), and the
        score goes to the evolution as the reaction to the PREVIOUS turn (the
        user's choice: "Только предыдущий"). The server applies it to every
        evolvable role of that turn to the degree turn.reaction.degrees gives it
        (2026-12-19) -- as points to the version whose answer the user got or to
        the other one, or, with no tournament, as displeasure that past its
        threshold makes a mutation due (app/evolution_client.send_reaction;
        reforce Api2Evolution.apply_reaction). Independent of the tournaments' own judge.
        The scorer sees the last lines of the dialogue (2026-12-19).

        Every run is logged, including the overwhelmingly common no-reaction
        case, per explicit instruction ("Логировать все это надо").

        Returns the score (None when there was none) -- the start-rung advice
        of the same message reads it (app/rung_advice.py)."""
        from app.evolution_client import send_reaction, turn_roles
        from app.evolution_request import DIALOGUE_LINES
        from app.memory_topics import get_current_topic
        from app.plugins.voice_api import reaction_degrees, score_reaction

        if not previous_turn_id:
            log_event("engine", "reaction_skipped", tab_id=self.tab_id, reason="no previous turn")
            return
        open_actions_wire = [{"id": a.id, "summary": a.summary} for a in self.action_registry.open_actions()]
        track_id = get_current_topic(tab_profile.state_dir(self.workspace_dir, self.tab_id), self.tab_id)
        candidate_track_ids = [track_id] if track_id else []
        # The dialogue before the message (2026-12-19): the assistant's previous reply is in it,
        # so the scorer tells a reaction to the assistant from one to the matter itself.
        try:
            recent_dialogue = "\n".join(self.evolution_request_context(DIALOGUE_LINES).get("recentDialogue") or [])
        except Exception as exc:  # noqa: BLE001 -- the score goes on without it; logged
            log_event("engine", "reaction_dialogue_failed", tab_id=self.tab_id, error=str(exc))
            recent_dialogue = ""

        try:
            result = await score_reaction(message, open_actions_wire, candidate_track_ids, recent_dialogue)
        except Exception as exc:
            log_event("engine", "reaction_score_failed", tab_id=self.tab_id, error=str(exc))
            return None
        if result is None:
            return None

        score = max(-1.0, min(1.0, float(result.get("reaction_score") or 0.0)))
        sent_score = score if abs(score) >= REACTION_SCORE_THRESHOLD else 0.0
        log_event(
            "engine", "reaction_scored", tab_id=self.tab_id, reaction_score=score, sent_score=sent_score,
            turn_id=previous_turn_id, target_action_id=result.get("target_action_id"),
            target_track_id=result.get("target_track_id"), dialogue_window_len=len(message),
        )

        async def apply() -> None:
            # Every role of the previous turn, each to its degree (2026-12-19, the owner's
            # decisions): turn.reaction.degrees decides how far the reaction concerns each.
            # On a failure no degrees are sent and the server gives every role 1. A zero
            # score needs none (the server spends the turn).
            degrees: dict[str, float] | None = None
            if sent_score:
                roles = await turn_roles(previous_turn_id)
                if roles is not None:
                    degrees = await reaction_degrees(message, recent_dialogue, sent_score, roles)
                log_event("engine", "reaction_degrees", tab_id=self.tab_id, turn_id=previous_turn_id,
                          roles=[r["role"] for r in roles or []], degrees=degrees, roles_failed=roles is None,
                          degrees_failed=roles is not None and degrees is None)
            applied = await send_reaction(previous_turn_id, sent_score, degrees)
            log_event("engine", "reaction_applied", tab_id=self.tab_id, turn_id=previous_turn_id, score=sent_score,
                      degrees=degrees, applied=applied, failed=applied is None)

        # Sent on its own: the score is returned as soon as it is known (the start-rung advice waits for it).
        asyncio.ensure_future(apply())
        return score


def _named_in_approved_draft(tool_name: str, args: dict[str, Any], path: str, approved: list[tuple[str, str, str]]) -> bool:
    """Whether this call's text is one the owner said yes to after it was shown (_final_text_gate, the same call), and the
    shown draft names this file."""
    import os

    from app import own_identity_gate as gate

    body, name = gate.normalize(gate.body_of(args)), os.path.basename(str(path)).lower()
    return bool(name) and any(t == tool_name and b == body and name in shown.lower() for t, b, shown in approved)
