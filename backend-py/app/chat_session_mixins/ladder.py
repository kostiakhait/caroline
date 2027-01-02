from __future__ import annotations

import asyncio
import os

from app import aux_models, sw_codex
from app.chat_session_shared import *  # noqa: F401,F403 -- see that module's own header
from app import claude_ladder, codex_rungs, limit_pauses, rung_advice, task_cards, task_model


class LadderMixin:
    """The model ladder of a Claude or a Codex tab (app/claude_ladder.py): a turn starts on the cheapest model, or on
    the step the start-rung advice picks (app/rung_advice.py), an outside verifier decides whether the attempt finished
    the task, and if not the same session goes on with the next model. Claude's rungs are its family aliases; Codex's
    are its own models, chosen from Codex's model list by app/codex_rungs.py (2026-11-28).
    Hooks: _rung_advice_begin and _ladder_before_yield (_input_stream), _ladder_observe / _ladder_hold (the message
    loop, per wire message), _ladder_on_result (the loop, on a ResultMessage). Every failure falls back to "no ladder
    for this turn"."""

    _ladder: claude_ladder.LadderTurn | None = None
    _ladder_model: str | None = None     # the model the live client is set to (None: the CLI's own default)
    _ladder_last_result_at: float | None = None   # monotonic time of the last turn result: the cache's last use
    _ladder_raised_calls: int = 0         # calls made on raised rungs since the session last stood on the bottom one
    _refusal_pending: str | None = None  # a safety filter stopped this turn (its category): move up at the result
    _refusal_floor: int = 0               # rungs below this were refused on this context: not started on again
    _codex_rungs_task: "asyncio.Future[tuple[str, ...] | None] | None" = None   # this session's Codex rungs (codex_rungs)
    _reaction_task: "asyncio.Future[Any] | None" = None     # turn.reaction.score of the latest real message (submit())

    def _ladder_reset(self) -> None:
        self._ladder = None
        self._ladder_model = None
        self._ladder_last_result_at = None
        self._ladder_raised_calls = 0
        self._refusal_pending = None
        self._refusal_floor = 0
        self._codex_rungs_task = None

    def _ladder_provider(self) -> str:
        return "openai" if getattr(self, "engine_kind", "") == "openai" else "claude"

    async def _ladder_rungs(self) -> tuple[str, ...] | None:
        """This session's rungs, cheapest first, up to the highest model of an agent's tab (_ladder_ceiling)."""
        rungs = await self._ladder_rungs_all()
        return self._ladder_ceiling(rungs) if rungs else rungs

    def _ladder_ceiling(self, rungs: tuple[str, ...]) -> tuple[str, ...]:
        """An agent's highest model (its record's maxModel; Caroline sets it by how hard the work is, the owner 2026-12-30):
        the rungs above it are not there for its turns, so neither the advice nor the stall guard climbs past it. On
        another ladder (Codex) the same place counted from the bottom, as the lowest model (claude_ladder.floor_rung)."""
        try:
            from app import akinakes_agents

            ceiling = akinakes_agents.max_model_of_tab(self.tab_id)
        except Exception:  # noqa: BLE001 -- no ceiling: the whole ladder
            return rungs
        if not ceiling:
            return rungs
        return rungs[:claude_ladder.floor_rung([ceiling], rungs) + 1]

    async def _ladder_rungs_all(self) -> tuple[str, ...] | None:
        """This session's rungs, cheapest first: Claude's family aliases, or the Codex models app/codex_rungs.py chose
        from Codex's model list (asked once per session; None: no ladder)."""
        if getattr(self, "engine_kind", "") != "openai":
            return claude_ladder.RUNGS
        if getattr(self, "engine_sw", False):
            return sw_codex.RUNGS          # SW on Codex: the owner's fixed ladder, not Codex's own model list
        if self._codex_rungs_task is None:
            self._codex_rungs_task = asyncio.ensure_future(self._codex_rungs_resolve())
        try:
            return await asyncio.shield(self._codex_rungs_task)
        except Exception:  # noqa: BLE001 -- _codex_rungs_resolve never raises; a cancelled one is no ladder
            return None

    async def _codex_rungs_resolve(self) -> tuple[str, ...] | None:
        try:
            list_models = getattr(getattr(self, "client", None), "list_models", None)
            models = await list_models() if list_models is not None else None
            resolution = await codex_rungs.resolve(self.workspace_dir, models)
            if resolution.note:
                await self._send_ladder_note(resolution.note)
            log_event("engine", "codex_rungs_for_session", tab_id=self.tab_id, rungs=list(resolution.rungs or ()))
            return resolution.rungs
        except Exception as exc:  # noqa: BLE001 -- no rungs: the tab runs on one model
            log_event("engine", "codex_rungs_resolve_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return None

    async def _send_ladder_note(self, text: str) -> None:
        """A line for the owner in the chat (a change of the Codex rungs), through the same steps as a reply."""
        wire = await self._translate_wire_visible_text({
            "type": "assistant", "parent_tool_use_id": None,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        })
        if wire is not None:
            await self.send({"type": "sdk_message", "message": wire, "isVoice": False})

    def _rung_advice_begin(self, item: dict[str, Any]) -> None:
        """Starts the start-rung advice for a real user's message as soon as _input_stream takes it, so it runs
        alongside the memory advisor; _ladder_before_yield waits for it. Internal notes and the ladder's own
        continuations are not advised."""
        try:
            if item.get("ladder_continuation") or not item.get("memory_advice_for") or not self._ladder_active():
                return
            request = claude_ladder.user_text_of(item["message"]) or item["memory_advice_for"]
            item["rung_advice_task"] = asyncio.ensure_future(self._rung_advise(request))
        except Exception as exc:  # noqa: BLE001 -- no advice: the turn starts where it always did
            log_event("engine", "turn_rung_advice_start_failed", tab_id=self.tab_id, error=str(exc)[:200])

    async def _rung_advise(self, request: str) -> tuple[int | None, str]:
        rungs = await self._ladder_rungs()
        if not rungs:
            return None, ""
        engine = "codex" if self._ladder_provider() == "openai" else "claude"
        if getattr(self, "engine_sw", False):
            ladder = list(zip(rungs, sw_codex.GOOD_FOR))   # the SW rungs' own roles, cheapest to strongest
        else:
            ladder = codex_rungs.ladder(rungs) if engine == "codex" else rung_advice.CLAUDE_LADDER
        return await rung_advice.advise(
            engine, ladder, request, self._ladder_recent_dialogue(), self.workspace_dir, self.tab_id, self._reaction_task,
        )

    async def _rung_advice_result(self, item: dict[str, Any]) -> tuple[int | None, str]:
        task = item.pop("rung_advice_task", None)
        if task is None:
            return None, ""
        try:
            return await task
        except Exception:  # noqa: BLE001 -- advise() never raises; a cancelled task is no advice
            return None, ""

    def _ladder_active(self) -> bool:
        if os.environ.get("CAROLINE_NO_LADDER") == "1":
            return False
        override = get_model_override(self.workspace_dir, self._ladder_provider())
        return claude_ladder.ladder_enabled(override, getattr(self, "engine_kind", ""))

    async def _ladder_set_model(self, model: str, bottom: str | None = None) -> bool:
        if self._ladder_model == model:
            return True
        client = getattr(self, "client", None)
        try:
            await client.set_model(model)
        except Exception as exc:  # noqa: BLE001 -- no ladder, the turn runs on whatever the client has
            log_event("engine", "claude_ladder_set_model_failed", tab_id=self.tab_id, model=model, error=str(exc)[:200])
            return False
        self._ladder_model = model
        if model == (bottom or claude_ladder.RUNGS[0]):
            self._ladder_raised_calls = 0
        return True

    async def _ladder_set_turn_model(self, turn: claude_ladder.LadderTurn) -> bool:
        ok = await self._ladder_set_model(turn.model, turn.rungs[0])
        if ok and turn.hold is not None and turn.rung > 0:
            # The task's one raise is spent: it stays on this model to its end (app/task_model.py).
            turn.hold.keep(self._ladder_mode(), turn.model, raised=(turn.escalations or ["raised"])[-1])
            log_event("engine", "task_model_raised", tab_id=self.tab_id, key=turn.hold.key, to=turn.model)
        return ok

    def _ladder_mode(self) -> str:
        return limit_pauses.mode_of(self)

    def _task_hold(self) -> Any:
        """What holds this session's model: its task, or the dialogue itself (None: nothing, the turn is advised as before)."""
        try:
            return task_model.hold_of(self.tab_id, bool(getattr(self, "headless", False)))
        except Exception as exc:  # noqa: BLE001 -- the turn goes the old way
            log_event("engine", "task_hold_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return None

    def _refused_rung(self) -> int:
        """The rung of the model that was just refused: the turn's own, else the one the client stands on, else the
        pinned one. An unknown model counts as the one below the top, so there is exactly one more to try."""
        turn = self._ladder
        if turn is not None and turn.active:
            return claude_ladder.rung_index(turn.model) or 0
        name = str(self._ladder_model or get_model_override(self.workspace_dir, "claude") or "").lower()
        return next((i for i, rung in enumerate(claude_ladder.RUNGS) if rung in name), len(claude_ladder.RUNGS) - 2)

    def _refusal_can_move_up(self) -> bool:
        top = len(self._ladder_ceiling(claude_ladder.RUNGS)) - 1   # an agent's highest model bounds this step too
        turn = self._ladder
        if turn is not None and turn.active and isinstance(turn.hold, task_model.CardHold):
            return getattr(self, "engine_kind", "") == "claude" and not turn.is_top
        return getattr(self, "engine_kind", "") == "claude" and self._refused_rung() < top

    async def _refusal_on_result(self) -> bool:
        """The result of a turn a safety filter stopped. True: the next model up has been given the turn (nothing of the
        refused attempt is shown). A model pinned in Settings comes back with the next message (_ladder_before_yield)."""
        category, self._refusal_pending = self._refusal_pending, None
        if category is None:
            return False
        refused = self._refused_rung()
        turn = self._ladder if self._ladder is not None and self._ladder.active else None
        top = len(self._ladder_ceiling(claude_ladder.RUNGS)) - 1
        higher = claude_ladder.RUNGS[refused + 1] if refused < top else None
        if turn is not None and isinstance(turn.hold, task_model.DialogueHold):
            # The dialogue keeps one model; only a refusal by a filter takes it to another, since it has no answer otherwise.
            higher = claude_ladder.RUNGS[top] if refused < top else None
            if higher is not None:
                turn.rungs, turn.rung = (turn.model, higher), 0
        elif turn is not None and turn.hold is not None:
            higher = None if turn.is_top else turn.rungs[-1]     # a held task goes to the strongest at once, and once
        if higher is None or not await self._ladder_set_model(higher):
            await self._send_refusal_explanation()  # no model to hand it to: never leave the user without a word
            return False
        self._refusal_floor = max(self._refusal_floor, refused + 1)
        if turn is None:
            turn = claude_ladder.LadderTurn(user_text=self._narration_task(), rung=refused)
            self._ladder = turn
        turn.next_rung(f"stopped by a safety filter ({category or 'no category'})")
        if turn.hold is not None:
            turn.hold.keep(self._ladder_mode(), higher, raised=turn.escalations[-1])
        log_event("engine", "classifier_refusal_moved_up", tab_id=self.tab_id, to=higher, category=category or None)
        self._queue_note_for_next_rung(
            "[Internal: the previous model's answer to the latest message was stopped by an automatic safety filter before "
            "the user saw it. Answer the user's latest message now. Do not mention this note or the filter.]"
        )
        return True

    async def _send_refusal_explanation(self) -> None:
        wire = await self._translate_wire_visible_text({
            "type": "assistant", "parent_tool_use_id": None,
            "message": {"role": "assistant", "content": [{"type": "text", "text": SAFETY_FILTER_EXPLANATION}]},
        })
        if wire is not None:
            await self.send({"type": "sdk_message", "message": wire, "isVoice": self.turn_is_voice})

    async def _send_gave_up(self, turn: claude_ladder.LadderTurn) -> None:
        # The stopped task is stopped for good (owner, 2026-12-23: a task goes on openly with the narrator, or stops with a
        # report -- never on in internal turns). Its operations still running are cancelled like on Stop: their completion
        # notes used to start turns of their own that took the task up again with no narrator (live: a failed request_info).
        cancelled = REGISTRY.cancel_for_tab(self.tab_id)
        if cancelled:
            log_event("engine", "claude_ladder_gave_up_cancelled_operations", tab_id=self.tab_id, count=cancelled)
        try:
            # must_show: the report of why the task stopped is never withheld by the reply checks (live 2026-12-23: the
            # review turned the old fixed line into [[NO_UPDATE]] and the owner was never told).
            wire = await self._translate_wire_visible_text({
                "type": "assistant", "parent_tool_use_id": None,
                "message": {"role": "assistant", "content": [{"type": "text", "text": claude_ladder.gave_up_text(turn)}]},
            }, must_show=True)
            if wire is None:
                return
            await self.send({"type": "sdk_message", "message": wire, "isVoice": self.turn_is_voice})
            self.real_user_turn_answered = True
            self.last_visible_output_at = time.monotonic()
            self.turn_saw_any_visible_text = True
            if self.pending_is_real_user:
                self._turn_last_visible_text = claude_ladder.visible_text(wire)
        except Exception as exc:  # noqa: BLE001 -- the turn still ends
            log_event("engine", "claude_ladder_gave_up_text_failed", tab_id=self.tab_id, error=str(exc)[:200])

    async def _ladder_before_yield(self, item: dict[str, Any]) -> None:
        """Called by _input_stream for each queued message just before the SDK gets it."""
        try:
            if item.get("ladder_continuation"):
                return  # the next rung of the turn in progress: the model was set when the verdict came
            if self._ladder is not None and self._ladder.active and self._ladder_active():
                # A message arrived while the turn is still being judged: it joins that turn. Starting a new one here
                # would drop the replies held for the verdict.
                # A message that arrives during the turn (an agent's bus note, plan 1e) is part of what the checker reads.
                joined = claude_ladder.user_text_of(item["message"]) or claude_ladder.internal_text_of(item["message"])
                self._ladder.user_text = (self._ladder.user_text + "\n" + (joined or "")).strip()
                task = item.pop("rung_advice_task", None)
                if task is not None:
                    task.cancel()
                return
            self._ladder = None
            if not self._ladder_active():
                # A model pinned in Settings applies from this message on, also to a client the ladder had moved.
                pinned = get_model_override(self.workspace_dir, self._ladder_provider())
                if pinned and getattr(self, "engine_kind", "") in ("claude", "openai") and self._ladder_model not in (None, pinned):
                    await self._ladder_set_model(pinned)
                return
            rungs = await self._ladder_rungs()
            if not rungs:
                task = item.pop("rung_advice_task", None)
                if task is not None:
                    task.cancel()
                return              # Codex without rungs (app/codex_rungs.py): one model, no ladder
            text = (claude_ladder.user_text_of(item["message"]) or item.get("memory_advice_for")
                    or claude_ladder.internal_text_of(item["message"]) or "")
            advised, why = await self._rung_advice_result(item)
            real_user = bool(item.get("memory_advice_for"))
            floor = self._ladder_floor(text, rungs)
            hold = self._task_hold()
            if hold is not None:
                mode = self._ladder_mode()
                last = self._ladder_last_result_at
                hold.rest(last is None or time.monotonic() - last > claude_ladder.CACHE_TTL_S)
                floor = max(floor, self._refusal_floor)
                # One task, one model (app/task_model.py): the advice above only says whether the turn may act for the user.
                turn = claude_ladder.LadderTurn(user_text=text, real_user=real_user, stall_step=True, hold=hold,
                                                rungs=task_model.rungs_for_turn(hold, mode, rungs, floor))
                turn.handed = bool(item.get("task_turn")) or task_model.is_note(text)
                if turn.handed:
                    turn.rungs = turn.rungs[:1]
                if await self._ladder_set_turn_model(turn):
                    self._ladder = turn
                    log_event("engine", "claude_ladder_turn_started", tab_id=self.tab_id, model=turn.model, held_by=hold.key,
                              can_raise=len(turn.rungs) > 1, handed=turn.handed)
                return
            current = claude_ladder.rung_index(self._ladder_model, rungs)
            simple = advised is not None and rung_advice.clearly_simple(self.tab_id) is True
            rung = claude_ladder.start_rung(advised, simple, current, max(self._refusal_floor, floor), len(rungs))
            if current is not None and rung < current:
                last = self._ladder_last_result_at
                cold = last is None or time.monotonic() - last > claude_ladder.CACHE_TTL_S
                if not claude_ladder.may_descend(cold, real_user, self._ladder_raised_calls):
                    log_event("engine", "claude_ladder_kept_rung", tab_id=self.tab_id, kept=rungs[current],
                              wanted=rungs[rung], real_user=real_user)
                    rung = current
            turn = claude_ladder.LadderTurn(user_text=text, rung=rung, start_rung=rung, real_user=real_user, rungs=rungs,
                                            stall_step=True)   # one rung at a time in every mode (2026-12-19)
            if await self._ladder_set_turn_model(turn):
                self._ladder = turn
                log_event("engine", "claude_ladder_turn_started", tab_id=self.tab_id, model=turn.model,
                          advised_rung=advised, clearly_simple=simple, kept=current is not None and rung == current,
                          floor=rungs[floor] if floor else None, why=why[:300])
        except Exception as exc:  # noqa: BLE001
            self._ladder = None
            log_event("engine", "claude_ladder_start_failed", tab_id=self.tab_id, error=str(exc)[:200])

    def _ladder_floor(self, text: str, rungs: tuple[str, ...]) -> int:
        """The lowest rung of this turn (plan 1e): an agent's own (its record's minModel), and Opus for Caroline taking what
        agents sent her tab. 0 when nothing asks for more."""
        try:
            from app import akinakes_agents

            return claude_ladder.floor_rung([akinakes_agents.min_model_of_tab(self.tab_id),
                                             akinakes_agents.min_model_of_turn(text)], rungs)
        except Exception as exc:  # noqa: BLE001 -- no floor: the turn starts where the advice says
            log_event("engine", "claude_ladder_floor_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return 0

    def _ladder_task_decides(self) -> bool:
        """This session does a task: a turn of it that ended asking, or with work still running, is no failed attempt, and its
        result is checked by the dialogue (app/task_executors.py settle)."""
        card = task_model.card_of_tab(self.tab_id)
        return card is not None and card["kind"] in (task_cards.TASK, task_cards.OWN)

    def _ladder_criteria(self) -> str:
        """What the work of this tab is accepted by, for the checker: an agent's purpose, conditions and corrections."""
        try:
            from app import akinakes_agents

            return akinakes_agents.acceptance_criteria(self.tab_id)
        except Exception:  # noqa: BLE001
            return ""

    def _ladder_observe(self, wire: dict[str, Any] | None) -> None:
        turn = self._ladder
        if turn is not None and turn.active and wire is not None:
            turn.observe(wire)

    async def _ladder_stall_check(self) -> None:
        """After each message of the turn: a turn that fails again and again, repeats the same tool, or has run very long (the
        limits in app/claude_ladder.py) is moved up to the top model at once, in the middle of the turn -- the session is the
        same, the next call is made by the stronger model. The end-of-turn verifier never sees such a turn in time: it is only
        asked when the turn ends."""
        turn = self._ladder
        if turn is None or not turn.active:
            return
        try:
            stuck = turn.stuck_reason()
            if stuck:
                # There is no stronger model to hand it to: the turn is interrupted, and its result tells the user
                # (_ladder_on_result). In every engine, since nothing goes on after it.
                log_event("engine", "claude_ladder_gave_up", tab_id=self.tab_id, model=turn.model, reason=stuck, calls=turn.calls)
                turn.gave_up = stuck
                try:
                    await self.client.interrupt()
                except Exception:
                    turn.gave_up = ""       # not stopped: the next message tries again
                    raise
                return
            reason = turn.stall_reason()
            if not reason:
                return
            was = turn.model
            turn.raise_after_stall(reason)
            if await self._ladder_set_turn_model(turn):
                log_event("engine", "claude_ladder_stall_raised", tab_id=self.tab_id, frm=was, to=turn.model, reason=reason,
                          calls=turn.calls, failures=turn.failures)
                if getattr(self, "engine_kind", "") == "openai":
                    # Codex takes a model per turn only: the running turn is interrupted, and its result starts the same
                    # work on the top model in the same thread (_ladder_on_result).
                    turn.restart_note = claude_ladder.restart_note(reason)
                    await self.client.interrupt()
                else:
                    # The same session goes on with the top model, whose messages are not held: what the lower rung
                    # said is sent now, in its place. It used to wait for the turn's end and go out AFTER the top
                    # model's answer -- a background turn then relayed that early line as its result and the answer
                    # was lost (2026-12-02, the 14:00 mail report: "Сейчас проверю почту..." instead of the report).
                    await self._ladder_flush(turn)
            else:
                turn.rung = claude_ladder.rung_index(was, turn.rungs) or 0       # could not switch: the turn stays where it was
        except Exception as exc:  # noqa: BLE001 -- the turn goes on as it was
            log_event("engine", "claude_ladder_stall_check_failed", tab_id=self.tab_id, error=str(exc)[:200])

    def _ladder_hold(self, wire: dict[str, Any] | None) -> bool:
        """True: this assistant message waits for the verdict (it is kept, not sent)."""
        turn = self._ladder
        if turn is None or not turn.active or turn.is_top or wire is None or wire.get("type") == "result":
            return False
        if not turn.should_hold(wire):
            return False
        turn.held.append({"message": wire})
        return True

    async def _ladder_release_lines_between_calls(self, wire: dict[str, Any] | None) -> None:
        """A tool call of the turn: what the rung held back before it were lines between calls, they go out now, in order
        (claude_ladder.calls_a_tool)."""
        turn = self._ladder
        if turn is None or not turn.active or not turn.held or not claude_ladder.calls_a_tool(wire):
            return
        await self._ladder_flush(turn)

    async def _ladder_flush(self, turn: claude_ladder.LadderTurn) -> None:
        """Sends what was held back, through the same steps a message normally takes."""
        held, turn.held = turn.held, []
        for entry in held:
            wire = _strip_no_update_from_wire(entry["message"], self.tab_id)
            if wire is not None:
                wire = await self._translate_wire_visible_text(wire)
            if wire is None:
                continue
            await self.send({"type": "sdk_message", "message": wire, "isVoice": self.turn_is_voice})
            self.real_user_turn_answered = True
            if claude_ladder.visible_text(wire):
                self.last_visible_output_at = time.monotonic()
                self.turn_saw_any_visible_text = True
                self.consecutive_narration_count = 0
                if self.pending_is_real_user:
                    self._turn_last_visible_text = claude_ladder.visible_text(wire)

    async def _ladder_on_result(self, message: Any) -> bool:
        """The turn's ResultMessage. True: it is swallowed (the attempt was rejected, the next rung has been
        started); False: handle it as usual (the held replies have been sent)."""
        fake = (self.hang_interrupt_result_pending or self.ignore_next_result_recovery
                or self.forced_compaction_result_pending or self.clear_tab_result_pending)
        turn = self._ladder
        if not fake:
            self._ladder_last_result_at = time.monotonic()
        if turn is None or not turn.active or fake:
            return False
        if self.user_stop_requested or self._stop_killed_idle_engine:
            # The result of a turn the owner had just stopped: the engine finished it before the kill reached it. Nothing of
            # it is shown, judged or continued on a higher rung -- Stop is final (2026-12-18, live: "the stop button does
            # not take her the first time": the stopped turn's answer still arrived, and a rejected attempt queued the next
            # rung).
            turn.active, turn.held = False, []
            log_event("engine", "claude_ladder_result_dropped_after_stop", tab_id=self.tab_id)
            return True
        if turn.gave_up:
            # The top model was stopped for repeating failed calls (_ladder_stall_check): the user hears that it is not done, and why.
            # The check after the turn ("did you finish?") would send the same model back into the same loop.
            turn.active, turn.held = False, []
            self._post_turn_checks_halted = True
            await self._send_gave_up(turn)
            return False
        if turn.restart_note:
            # The stall guard stopped this Codex turn: nothing of it is shown, the top model goes on in the same thread.
            note, turn.restart_note = turn.restart_note, ""
            turn.held, turn.trace, turn.open_calls = [], [], {}
            log_event("engine", "claude_ladder_stall_restarted", tab_id=self.tab_id, to=turn.model)
            self._queue_note_for_next_rung(note)
            return True
        try:
            usage = getattr(message, "usage", None)
            log_event("engine", "claude_ladder_rung_done", tab_id=self.tab_id, model=turn.model,
                      is_error=bool(getattr(message, "is_error", False)), usage=usage if isinstance(usage, dict) else None)
            candidate = claude_ladder.candidate_text(turn, getattr(message, "result", None))
            is_error = bool(getattr(message, "is_error", False))
            action, note = "done", ""
            if turn.handed or self._ladder_task_decides():
                pass             # the work is an executor's: nothing in this reply is an unfinished attempt at it
            elif not turn.is_top and not is_error and (blanks := claude_ladder.blanks_note(candidate)):
                action, note = "up", blanks
            elif not turn.is_top and not is_error and (unused := turn.unused_lookup()):
                action, note = "up", unused
            elif claude_ladder.needs_verdict(turn, candidate, is_error):
                from app.small_model_engine import verify_claude_attempt

                action, note = await verify_claude_attempt(
                    turn.user_text, candidate, list(turn.trace), not turn.is_top, self.tab_id, self._ladder_recent_dialogue(),
                    **({"model": aux_models.verifier()} if aux_models.verifier() else {}),
                    can_retry=not turn.retried, criteria=self._ladder_criteria(),
                )
            if action == "retry":
                turn.retry_rung(note)
                log_event("engine", "claude_ladder_retried", tab_id=self.tab_id, model=turn.model, note=note[:200])
                self._ladder_queue_continuation(turn, note)
                return True
            if action == "up" and not turn.is_top:
                turn.next_rung(note)
                if await self._ladder_set_turn_model(turn):
                    log_event("engine", "claude_ladder_escalated", tab_id=self.tab_id, to=turn.model, note=note[:200])
                    self._ladder_queue_continuation(turn, note)
                    return True
                turn.rung -= 1  # could not switch: the attempt stands
        except Exception as exc:  # noqa: BLE001 -- the reply must still go out
            log_event("engine", "claude_ladder_result_failed", tab_id=self.tab_id, error=str(exc)[:200])
        turn.active = False
        if turn.rung > 0:
            self._ladder_raised_calls += turn.calls
        if turn.real_user and turn.hold is None:
            codex = self._ladder_provider() == "openai"
            rung_advice.record(self.workspace_dir, self.tab_id, "codex" if codex else "claude", turn.user_text,
                               (list(zip(turn.rungs, sw_codex.GOOD_FOR)) if getattr(self, "engine_sw", False)
                                else codex_rungs.ladder(turn.rungs) if codex else rung_advice.CLAUDE_LADDER),
                               turn.start_rung, turn.rung, turn.escalations)
        await self._ladder_flush(turn)
        return False

    def _ladder_recent_dialogue(self) -> str:
        """The exact record of the last messages (app/dialogue_log.py), for the verifier: what was done and shown earlier."""
        try:
            from app import dialogue_log

            entries = dialogue_log.select(dialogue_log.read_entries(self.workspace_dir, self.tab_id), limit=8)
            text = dialogue_log.render(entries)
            return "" if text == "(no messages match)" else text[-5000:]
        except Exception:  # noqa: BLE001
            return ""

    def _ladder_queue_continuation(self, turn: claude_ladder.LadderTurn, note: str) -> None:
        self._queue_note_for_next_rung(claude_ladder.continuation_note(turn, note))

    def _queue_note_for_next_rung(self, note: str) -> None:
        text = _SYNTHETIC_TURN_MARKER + note
        self.queue.insert(0, {
            "message": {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]},
                        "parent_tool_use_id": None},
            "is_voice": self.turn_is_voice,
            "memory_advice_for": None,
            "ladder_continuation": True,
        })
        self._queue_event.set()
