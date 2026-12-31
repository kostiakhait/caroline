from __future__ import annotations

from app.chat_session_shared import *  # noqa: F401,F403 -- see that module's own header
from app import sw_codex

FAST_GATE_MEMORY_WAIT_S = 5.0


class SmallModelTurnMixin:
    def _start_small_model_turn(self, text: str, attachments: list[Any], is_real_user: bool, is_voice: bool, suppress_narration: bool = False,
                                request_text: str | None = None, relay: bool = False) -> None:
        self.small_model_turn_is_real_user = is_real_user
        self._take_owed_content(is_real_user, new_turn=True)
        # Bug fix (2026-10-28), confirmed live ("вкладка 2, нет нарратора", a typed request answered by sw
        # after the tab switched from claude): submit() hands every sw turn to _route_sw_turn BEFORE it
        # sets current_turn_suppress_narration, so a proactive nudge from the claude days of the tab
        # (suppress defaults to True) left the flag stuck and the narrator returned silently, no log line,
        # for every sw turn after it -- the same incident submit()'s own 2026-10-19 comment describes.
        # Set per new turn here, where every sw turn starts: a real user's turn is never suppressed.
        self.current_turn_suppress_narration = suppress_narration and not is_real_user
        if is_real_user:
            self.turn_narration_remarks = []
        # Bug fix (2026-10-09): turn_is_voice was only ever set by _input_stream, which an
        # sw-mode turn never goes through -- so every narration remark of an sw turn went
        # out with isVoice=False and was never spoken or animated, voice turn or not.
        self.turn_is_voice = is_voice
        log_event("engine", "small_model_turn_attempting", tab_id=self.tab_id, text_len=len(text), is_real_user=is_real_user)
        self._begin_turn_matter({"memory_advice_for": text if is_real_user else None,
                                 "message": {"message": {"content": [{"type": "text", "text": text}]}}})
        model_text = text
        if attachments:
            # Saved to workspace/uploads/ like the SDK path does, so tools can open the file by path.
            saved_lines = []
            for a in attachments:
                if isinstance(a, dict) and a.get("dataBase64"):
                    saved_path = _save_attachment_to_uploads(a)
                    saved_lines.append(f"- {saved_path} ({a.get('mimeType') or 'unknown type'})")
                else:
                    saved_lines.append(f"- {a.get('name') if isinstance(a, dict) else a} (not saved: no data)")
            model_text = f"{text}\n[The user attached these files, saved locally:\n" + "\n".join(saved_lines) + "\n]"
        # Mirrors submit()'s own is_real_user bookkeeping (see its comments for
        # why each field exists). Real-user-only state (silent-wait nudge, crash
        # recovery of a pending question) is skipped for internal turns.
        self.pending_user_text = text
        self.pending_is_real_user = is_real_user
        self._turn_last_visible_text = None
        self.pending_attachments = []
        self.turn_pending = True
        self.last_activity = time.monotonic()
        self.last_user_activity = time.monotonic()
        self.last_visible_output_at = time.monotonic()
        self.consecutive_narration_count = 0
        self._pending_tool_calls = {}
        self.turn_tool_outcomes = {}
        self.turn_action_log = []
        if is_real_user:
            self._dr_begin_sw(text)
        else:
            self._dr_reset()
        if is_real_user:
            self._post_turn_check_rounds = 0
            self._post_turn_checks_halted = False
            self.last_real_user_turn_at = time.monotonic()
            self.last_real_user_turn_started_at_ms = time.time() * 1000
            self.real_user_turn_answered = False
            self.silence_nudge_sent_for_turn = False
            self.last_real_user_question = text
            # Per explicit instruction (2026-10-11): same re-check as the SDK
            # path's own submit() -- see that call site's comment for why.
            asyncio.ensure_future(self._check_permission_guard(on_user_message=True))
            refresh_language_in_background(self.last_saved_session_id, self.tab_id)
            save_pending_turn(self.workspace_dir, self.tab_id, text, [])

        self.small_model_active = True
        self.small_model_live_dialogue = None
        self.small_model_activity = []
        self._reset_voice_narration()
        self._narration_turn_started_at = time.monotonic()
        self._small_model_task = asyncio.create_task(self._run_small_model_turn(model_text, is_voice, is_real_user, request_text, relay))
    def _end_small_model_turn(self, start_queued_real_turn: bool = True) -> None:
        self.small_model_active = False
        self.turn_is_voice = False
        self._reset_voice_narration()
        self.small_model_live_dialogue = None
        self.small_model_pending_comments = []
        self._small_model_task = None
        self._fast_only_turn = False
        if start_queued_real_turn and self.small_model_queued_real_turns and not sw_codex.small_model(
                load_chat_mode(self.workspace_dir, self.tab_id)):
            queued, self.small_model_queued_real_turns = self.small_model_queued_real_turns, []
            for text, attachments, is_voice in queued:
                self.submit(text, attachments, True, is_voice)
            return
        if start_queued_real_turn and self.small_model_queued_real_turns:
            text, attachments, is_voice = self.small_model_queued_real_turns.pop(0)
            log_event("engine", "small_model_queued_real_turn_starting", tab_id=self.tab_id, text_len=len(text), remaining=len(self.small_model_queued_real_turns))
            self._start_small_model_turn(text, attachments, True, is_voice)
    async def _run_small_model_turn(self, text: str, is_voice: bool, is_real_user: bool = True, request_text: str | None = None,
                                  relay: bool = False) -> None:
        # Bug fix (2026-10-15), confirmed live ("вкладка 2, где нарратор?"):
        # same root cause as the "sw chat mode" fix just above this method
        # (search its own comment for "LOOKED dead while it wasn't") --
        # conn_state is set to "limited"/"restarting"/etc. ONLY by the SDK
        # engine's own message loop, and NOTHING ever reset it back to
        # "connected" when a turn instead gets answered via this small-model
        # fallback path (e.g. Codex hit its usage limit mid-turn, self-heal
        # escalated to small_model_engine.py to actually finish the work).
        # _check_progress_narration's own gate (`conn_state.get("kind") !=
        # "connected"`) then stayed permanently closed for the rest of the
        # session, even while this method's own real tool activity kept
        # right on going underneath it -- the turn was never actually
        # finished, but the narrator had no way to know that, because the
        # one signal it trusts for "is anything really happening" was stuck
        # reporting the OLD engine's failure. Reset here, not only at
        # _finish_small_model_turn_answered's very end, so narration (and
        # anything else gated on conn_state) is unblocked for the actual
        # DURATION of this fallback's work, not just after it's already over.
        fast_only = self._fast_only_turn
        if not fast_only:
            self._set_conn_state("connected")
        persona = get_persona(self.workspace_dir)
        recent_dialogue_lines = _read_recent_dialogue_lines(
            self.last_saved_session_id, self.tab_id, self.workspace_dir, RECENT_DIALOGUE_WINDOW,
        )
        # The language of this turn is the one the user wrote this message in; the tab's resolved language only
        # backs it up (it does not exist yet on a tab's first turn, and "English" is then a wrong default).
        from app.language_hint import guess_language_from_text

        user_language = guess_language_from_text(text) if is_real_user else None
        language = user_language or current_language_name(self.tab_id)
        history_messages, history_summary = (None, None) if fast_only else await self._sw_history_context()
        if fast_only:
            self._sw_turn_recorder = None

        def on_live_dialogue_update(lines: list[str]) -> None:
            self.small_model_live_dialogue = lines

        def get_new_user_comments() -> list[str] | None:
            if not self.small_model_pending_comments:
                return None
            comments = self.small_model_pending_comments
            self.small_model_pending_comments = []
            return comments

        # This turn's own list (_start_small_model_turn just made it). Seen live
        # (2026-10-10): after Stop, the cancelled turn's worker kept calling tools for
        # another ~30s, and its failures landed in the NEXT turn's facts -- the narrator
        # then told the user about a search the new request never made.
        turn_activity = self.small_model_activity
        # on_activity is also called from the worker thread the tier's tool loop runs in (a
        # tool call's "started"/result facts). There asyncio.create_task has no running loop:
        # it raised, so the status was never republished (the RuntimeWarning "coroutine
        # '_publish_status' was never awaited", 2026-10-29), and asyncio.Event.set from
        # another thread is not safe either. Both go to this loop instead.
        own_loop = asyncio.get_running_loop()

        def wake_and_publish() -> None:
            # A new fact is what the narrator waits for: drafting starts now, not at the
            # loop's next tick (up to a second later).
            self._voice_narration_wake.set()
            # Bug fix (2026-10-03), explicit instruction: status is push-on-CHANGE
            # (turn_pending flips true once, _publish_status fires once, then nothing
            # republishes it) -- fine for the SDK path, where real SDK stream messages
            # keep last_activity/the UI otherwise occupied, but confirmed live for an
            # sw-mode turn running many minutes (an 8-mailbox check escalating through
            # tiers): the client's own "Working" display went stale well before the
            # turn actually finished, with no backend signal telling it anything was
            # still happening. Republish on every real operation -- same content each
            # time ("working"), but keeps a long-running turn's status visibly fresh
            # until the turn itself actually ends, not just until the first tick.
            asyncio.ensure_future(self._publish_status())

        def on_activity(line: str) -> None:
            if self.small_model_activity is not turn_activity:
                return
            # Ported from a teammate's branch (23665f1): a multi-line tool
            # result (e.g. web_search) could otherwise smuggle a fact past
            # line-based processing elsewhere -- one fact is one line.
            self.small_model_activity.append(" ".join(line.split())[:300])
            del self.small_model_activity[:-20]
            if self._lines_since_answer_candidate is not None:
                self._lines_since_answer_candidate += 1
            try:
                on_own_loop = asyncio.get_running_loop() is own_loop
            except RuntimeError:
                on_own_loop = False
            if on_own_loop:
                wake_and_publish()
            else:
                own_loop.call_soon_threadsafe(wake_and_publish)

        translate_answer = True
        from_cascade = False
        task_completed = False
        review_text = text
        try:
            if is_real_user:
                # The memory advisor (app/memory_advisor.py): before ANY tier answers, including the fast lane that
                # answers without tools, the code searches memory when the message implies it.
                from app.memory_advisor import memory_block

                if fast_only:
                    # A short wait only: a message that needs a longer look in memory is the engine's, which looks itself.
                    lookup = asyncio.ensure_future(memory_block(text, recent_dialogue_lines[-6:], self.tab_id))
                    done, _ = await asyncio.wait({lookup}, timeout=FAST_GATE_MEMORY_WAIT_S)
                    if not done:
                        lookup.cancel()
                        self._fast_lane_declined_to_engine(text, is_voice)
                        return

                if fast_only:
                    block = lookup.result()
                else:
                    remark = self._memory_search_remark()
                    try:
                        block = await memory_block(text, recent_dialogue_lines[-6:], self.tab_id, on_search=remark.start)
                    finally:
                        await remark.finish()
                if block:
                    text = f"{text}\n\n{block}"
                self._queue_split_parts()
            fast = None
            start_tier = None
            # Fast lane (2026-10-10 prototype, see small_model_engine.try_fast_answer):
            # real user questions only, and not with attachments (those need tools).
            if is_real_user and "[The user attached these files" not in text:
                fast, start_tier, first_remark, first_audio = await self._fast_lane_for_turn(
                    persona, text, recent_dialogue_lines, language, is_voice,
                )
                if fast is None and fast_only:
                    self._fast_lane_declined_to_engine(review_text, is_voice)
                    return
                if fast is None and first_remark and self._voice_narration_applies():
                    self._first_voice_remark = first_remark
                    self._first_voice_remark_covers_start = True
                    self._first_voice_remark_task = asyncio.create_task(
                        self._say_first_voice_remark(self._narration_turn_seq, first_remark, first_audio)
                    )
            if fast is not None:
                result = {"status": "answered", "text": fast}
                translate_answer = not answer_is_in_language(fast, language)
            else:
                result = await run_small_model_turn(
                    tab_id=self.tab_id, workspace_dir=self.workspace_dir, persona=persona, user_text=text,
                    recent_dialogue_lines=recent_dialogue_lines, language=language,
                    send=self.send, on_live_dialogue_update=on_live_dialogue_update,
                    get_new_user_comments=get_new_user_comments, on_activity=on_activity,
                    start_tier=start_tier, is_voice=is_voice,
                    history_messages=history_messages, history_summary=history_summary,
                    recorder=self._sw_turn_recorder,
                    formalize_request=is_real_user or self.proactive_turns_are_tasks,
                    request_text=request_text, relay=relay,
                    # Review of a tier's answer runs alongside its verification (_review_ahead);
                    # the voice narrator holds back meanwhile (_answer_being_checked).
                    on_candidate=(
                        (lambda candidate: (self._note_answer_candidate(), self._review_ahead(candidate, review_text),
                                            is_voice and self._speech_ahead(candidate, language)))
                        if is_real_user else None
                    ),
                )
                from_cascade = True
                task_completed = bool(result.get("completed"))
                if CASCADE_SKIP_TRANSLATION_WHEN_IN_LANGUAGE:
                    translate_answer = not answer_is_in_language(result["text"], language)
        except asyncio.CancelledError:
            # Stop button -- see stop()'s own small_model_active branch. Never starts a
            # queued real turn -- an explicit Stop means stop, not run the next thing.
            log_event("engine", "small_model_turn_cancelled", tab_id=self.tab_id)
            self._dr_reset()
            # Bug fix (2026-10-26), confirmed live: dispose() (the window closed / the tab's WS dropped)
            # cancels this task too, and this handler cleared the pending turn as if the user had pressed
            # Stop -- so the request was gone and nothing was resumed on reconnect. Only an explicit Stop
            # (session still live) discards it; a disposed session leaves it for main.py's resume.
            if not self.ended:
                clear_pending_turn(self.workspace_dir, self.tab_id)
            self.turn_pending = False
            self._end_small_model_turn(start_queued_real_turn=False)
            raise
        except Exception as exc:  # noqa: BLE001 -- this path must never wedge the session
            log_event("engine", "small_model_turn_unexpected_error", tab_id=self.tab_id, error=str(exc), error_type=type(exc).__name__)
            self._dr_reset()  # an error answer is not a delivery to check (same as an error result on the SDK path)
            result ={"status": "answered", "text": "I can't answer this right now -- please try again a little later."}

        from app.small_model_engine import _UNAVAILABLE_ANSWER, localized_unavailable_answer

        if not is_real_user and STARTUP_GREETING_NUDGE_TEMPLATE[:60] in text:
            if result.get("text") == _UNAVAILABLE_ANSWER:
                # The startup greeting is the first thing the user sees: when no model could write it, a plain
                # welcome is a better start than "I can't answer this right now".
                result["text"] = "Hello! I'm Caroline. I'm still getting ready -- give me a moment."
        if result.get("text") == _UNAVAILABLE_ANSWER:
            # See _UNAVAILABLE_ANSWER_BY_LANGUAGE: translating this line needs the very server that is down.
            fixed_answer = localized_unavailable_answer(language)
            if fixed_answer:
                result["text"] = fixed_answer
                translate_answer = False
        question_text = review_text if is_real_user else f"{_SYNTHETIC_TURN_MARKER}{review_text}"
        await self._finish_small_model_turn_answered(
            question_text, result["text"], is_voice, translate=translate_answer, write_result=from_cascade,
            task_completed=task_completed, language=user_language,
        )
    def _fast_lane_declined_to_engine(self, text: str, is_voice: bool) -> None:
        """The fast lane passed: the message, and whatever came in meanwhile, goes on to the engine in the same order."""
        queued, self.small_model_queued_real_turns = self.small_model_queued_real_turns, []
        comments, self.small_model_pending_comments = self.small_model_pending_comments, []
        self.turn_pending = False
        self._dr_reset()
        self._end_small_model_turn(start_queued_real_turn=False)
        log_event("engine", "fast_gate_to_engine", tab_id=self.tab_id, queued=len(queued) + len(comments))
        self.submit(text, [], True, is_voice, skip_fast=True)
        for comment in comments:
            self.submit(comment, [], not comment.startswith(_SYNTHETIC_TURN_MARKER), is_voice, skip_fast=True)
        for queued_text, attachments, queued_voice in queued:
            self.submit(queued_text, attachments, True, queued_voice, skip_fast=True)
    async def _sw_history_context(self) -> tuple[list[dict[str, Any]] | None, str | None]:
        """Phase 2b (2026-10-22, see app/sw_history.py): makes sure this turn's
        session exists, waits for the previous turn's background work (its
        tool-work summary, a compaction) so the history is complete, starts a
        recorder for this turn's tool calls, and returns the conversation so
        far as (messages, compressed-summary section). (None, None) when the
        sw history is still empty -- e.g. a tab whose earlier turns ran on
        Claude -- and the turn falls back to recent_dialogue_lines."""
        self._sw_turn_recorder = None
        session_id = _ensure_small_model_session(self.workspace_dir, self.tab_id, self.last_saved_session_id)
        if session_id is None:
            return None, None
        self.last_saved_session_id = session_id
        job = self._sw_history_job
        if job is not None and not job.done():
            try:
                await asyncio.wait_for(asyncio.shield(job), timeout=SW_HISTORY_WAIT_S)
            except asyncio.TimeoutError:
                log_event("engine", "sw_history_wait_timed_out", tab_id=self.tab_id, waited_s=SW_HISTORY_WAIT_S)
        self._sw_turn_recorder = sw_history.TurnRecorder(self.workspace_dir, session_id)
        summary, turns = sw_history.load(self.workspace_dir, session_id)
        if not turns and not summary:
            return None, None
        return sw_history.context_messages(turns), sw_history.summary_section(summary)
    async def _finish_small_model_turn_answered(
        self, question_text: str, text: str, is_voice: bool, translate: bool = True, write_result: bool = False,
        task_completed: bool = False, language: str | None = None,
    ) -> None:
        """language: the language the user wrote this message in, when it is known from the message itself.
        Synthesizes the same {assistant} + {result} wire pair a normal
        SDK turn's completion sends (see wire.py's message_to_wire), so
        chat.js needs no changes at all to render a small-model answer --
        it can't tell the difference from a real SDK turn's own reply.

        Also persists this exchange onto the tab's own SDK session .jsonl
        (see _append_small_model_turn_to_session's own docstring) -- both
        engines answer the same conversation and get used interchangeably
        turn by turn, so both must leave the SAME durable history behind,
        not two that silently diverge.

        Per explicit instruction (2026-09-15): forced-translates `text`
        here too, same as the full SDK path's own _translate_wire_visible_
        text -- this path is just as much a "real visible reply" as that
        one, and the small model's own language compliance is no more
        reliable than the full model's. Persists the TRANSLATED text (not
        the original) to the session .jsonl -- that's genuinely what
        Caroline said to the user, and every later reader of that history
        (recent-dialogue narration input, the 24h-dialogue file, a resumed
        SDK session) should see the same thing the user actually saw."""
        from app.plugins.voice_api import review_reply, translate_text

        # Same rule as the SDK path (_strip_no_update_from_wire): a silent
        # [[NO_UPDATE]] reply never reaches the visible dialog.
        silent = _NO_UPDATE_SENTINEL in text or _is_silent_reply_paraphrase(text)
        # Per explicit instruction (2026-10-13): review BEFORE translate, not
        # after -- reply.review needs the real original content to judge task
        # relevance/internal-mechanics leaks; reviewing already-translated text
        # was confirmed live to produce broken, often English, output
        # disconnected from what was actually said (review's own LLM defaulting
        # to English when asked to rewrite non-English input with no
        # instruction to preserve its language). Translating AFTER review
        # instead means whatever review actually decides to show is what gets
        # put into the right language, every time.
        # The final text's speech, alongside its review (2026-10-15): when the verifier
        # corrected the answer, nothing had been made ahead for the corrected text, and
        # live its first piece took 11.8s to synthesize after the review. The review
        # leaves a text unchanged far more often than not.
        # The human-readable result, after the verifier and before the review
        # (2026-10-22, explicit instruction) -- see app/sw_result_writer.py. Cascade
        # answers only: a fast-lane answer has no tool output in it to put into words.
        if write_result and not silent:
            from app.sw_result_writer import write_result

            text = await write_result(question_text, text, self.tab_id, task_completed=task_completed)
        if is_voice and not silent:
            self._speech_ahead(text, current_language_name(self.tab_id))
        try:
            reviewed = await self._reviewed(text, question_text)
        except Exception as exc:
            log_event("engine", "review_reply_failed", tab_id=self.tab_id, error=str(exc))
            reviewed = None
        if reviewed and reviewed != text:
            text = reviewed
        # review_reply can itself decide a message is internal-mechanics-only
        # and rewrite it down to the [[NO_UPDATE]] sentinel (or a silent-reply
        # paraphrase) -- confirmed live (2026-10-13): this was never checked
        # for afterward, so a would-be-silent rewrite just got translated and
        # shown anyway. Same rule as the original check above.
        if not silent and (_NO_UPDATE_SENTINEL in text or _is_silent_reply_paraphrase(text)):
            silent = True
            log_event("engine", "review_reply_produced_no_update", tab_id=self.tab_id, text=text)
        # translate=False: an answer already checked to be in the tab's language
        # (answer_is_in_language) -- the pass took 4-20s live and changed nothing.
        # No translation either while this tab's language is still unknown (its
        # first turn): current_language_name() then falls back to "English", and
        # the pass translated a correct Russian "Понял" into "I understood."
        # (seen on the test box, 2026-10-22). The model already answers in the
        # user's language; the language is resolved from this turn right after
        # it is persisted, so later turns are checked as before.
        if not silent and translate and (language is not None or _load_persisted_language(self.tab_id) is not None):
            try:
                translated = await translate_text(
                    text, language or current_language_name(self.tab_id), gender=get_persona_gender(self.workspace_dir),
                    addressee_gender=get_owner_profile(self.workspace_dir).gender, context=question_text,
                )
            except Exception as exc:
                log_event("engine", "small_model_translate_failed", tab_id=self.tab_id, error=str(exc))
                translated = None
            if translated and translated != text:
                log_event("engine", "small_model_translate_applied", tab_id=self.tab_id, original_len=len(text), translated_len=len(translated))
                text = translated
        # Same rule as the SDK path (_translate_wire_visible_text): a reply to an internal message (a finished background
        # task, a check) that only repeats what the user was told a moment ago is not shown.
        if not silent and await self._only_repeats(text, self.small_model_turn_is_real_user):
            silent = True
            log_event("engine", "repeat_reply_suppressed", tab_id=self.tab_id, text=text[:300], engine="sw")
        if not silent:
            left = await self._without_repeated_reminders(text, self.small_model_turn_is_real_user)
            silent = not left
            text = left or text
        # Per explicit instruction (2026-10-11): re-evaluate the permission
        # guard on every outbound message -- see _check_permission_guard's
        # own docstring for why this runs here too, not just in submit().
        # Not awaited here (2026-10-12): it takes ~3s (measured), all it does is set
        # a flag read at the next tool call, and this turn has none left -- the reply
        # is ready. submit() starts the same check the same way.
        asyncio.ensure_future(self._check_permission_guard())
        log_event("engine", "small_model_turn_answered_finishing", tab_id=self.tab_id, text_len=len(text))
        self._reset_voice_narration()
        if self._fast_only_turn:
            persisted_to = None      # the engine's own session is not written to beside it: it is told with the next message
            if not silent:
                self.pending_interim_notes.append(
                    f'you answered the user\'s message "{question_text[:500]}" yourself, at once: "{text[:1000]}"')
        else:
            persisted_to = _append_small_model_turn_to_session(self.workspace_dir, self.tab_id, self.last_saved_session_id, question_text, text)
        if persisted_to:
            self.last_saved_session_id = persisted_to
            if _load_persisted_language(self.tab_id) is None:
                refresh_language_in_background(persisted_to, self.tab_id)
        recorder, self._sw_turn_recorder = self._sw_turn_recorder, None
        if recorder is not None and recorder.session_id == self.last_saved_session_id:
            answer = "" if silent else text
            try:
                sw_history.append_turn(self.workspace_dir, recorder.session_id, recorder.turn_id, question_text, answer, recorder.calls)
                self._sw_history_job = asyncio.create_task(sw_history.after_turn(
                    self.workspace_dir, recorder.session_id, self.tab_id, recorder, question_text, answer,
                ))
            except Exception as exc:  # noqa: BLE001 -- the reply itself must still go out
                log_event("engine", "sw_history_append_failed", tab_id=self.tab_id, error=str(exc))
        assistant_wire = {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": text}],
                "model": "small-model",
                "stop_reason": "end_turn",
            },
            "session_id": self.last_saved_session_id,
            "parent_tool_use_id": None,
        }
        if not silent:
            # isVoice here too (2026-10-09): see _start_small_model_turn's turn_is_voice fix --
            # chat.js treats a turn as already spoken once a voiced narration remark of it
            # played, so without this the final answer itself would go unspoken.
            await self.send({"type": "sdk_message", "message": assistant_wire, "isVoice": is_voice})
            result_wire = {
                "type": "result",
                "subtype": "success",
                "duration_ms": 0,
                "is_error": False,
                "num_turns": 1,
                "session_id": self.last_saved_session_id,
                "total_cost_usd": 0.0,
                "result": text,
            }
            await self.send({"type": "sdk_message", "message": result_wire, "isVoice": is_voice})
        # The end-of-turn delivery check (app/delivery_report.py): what reached the window against this turn's tool calls.
        self._dr_finish_sw(recorder.calls if recorder is not None else [])
        self.real_user_turn_answered = True
        self.last_visible_output_at = time.monotonic()
        self.consecutive_narration_count = 0
        clear_pending_turn(self.workspace_dir, self.tab_id)
        self.turn_pending = False
        self._fire_promised_return_check()
        self._end_small_model_turn()
