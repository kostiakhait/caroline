from __future__ import annotations

import asyncio
import os

from app.chat_session_shared import *  # noqa: F401,F403 -- see that module's own header
from app import delivery_report

EARLIER_WINDOW_S = 30 * 60


class DeliveryReportMixin:
    """The end-of-turn check of what the user actually got (app/delivery_report.py). Hooks: _dr_begin (_input_stream,
    each real user message), _dr_observe (every wire message of the loop), the send wrapper installed by
    _dr_wrap_send (what really reached the window), _dr_finish (a real ResultMessage, after everything else has
    settled -- the ladder's verdict included). Nothing here can fail a turn or block the loop."""

    _dr: delivery_report.TurnRecord | None = None

    def _dr_wrap_send(self, send):
        async def recording_send(envelope):
            result = await send(envelope)
            if getattr(self, "window_detached", False):
                return result  # no window got it (the tab is closed, the session goes on): not "shown", not "delivered"
            try:
                if self._dr is not None:
                    self._dr.note_sent(envelope)
                self._dialogue_log_sent(envelope)
            except Exception:  # noqa: BLE001
                pass
            return result

        return recording_send

    def _dialogue_log_sent(self, envelope: Any) -> None:
        """What reached the window goes to the exact dialogue record (app/dialogue_log.py)."""
        if getattr(self, "headless", False):
            return
        text = delivery_report.delivered_text(envelope)
        if not text:
            return
        from app import dialogue_log

        kind = dialogue_log.REPORT if envelope.get("isDeliveryReport") else dialogue_log.SHOWN
        if text.startswith("[progress note] "):
            text, kind = text[len("[progress note] "):], dialogue_log.NOTE
        dialogue_log.append(self.workspace_dir, self.tab_id, dialogue_log.ASSISTANT, text, kind)

    def _dr_reset(self) -> None:
        self._dr = None

    # edition:cut claude-session code no longer reached
    def _dr_begin(self, item: dict[str, Any]) -> None:
        try:
            if item.get("ladder_continuation") or not item.get("memory_advice_for"):
                return  # an internal message, or the next rung of the turn in progress: not a new request
            text = item["memory_advice_for"]
            if self._dr is None:
                self._dr = delivery_report.TurnRecord(user_text=text)
            else:
                self._dr.user_text = (self._dr.user_text + "\n" + text).strip()
        except Exception as exc:  # noqa: BLE001
            self._dr = None
            log_event("engine", "delivery_report_begin_failed", tab_id=self.tab_id, error=str(exc)[:200])
    # edition:end

    def _dr_begin_sw(self, text: str) -> None:
        """An sw turn of a real user message opens the record (the sw path has no _input_stream); what reaches the window
        is recorded by the same send wrapper."""
        self._dr = delivery_report.TurnRecord(user_text=text)

    def _dr_finish_sw(self, calls: list[dict[str, Any]]) -> None:
        """An sw turn has ended and its answer was sent: its tool calls (the turn recorder's) are the work done."""
        if self._dr is None:
            return
        try:
            self._dr.work.trace.extend(delivery_report.sw_trace(calls))
        except Exception as exc:  # noqa: BLE001
            self._dr = None
            log_event("engine", "delivery_report_sw_trace_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return
        self._dr_finish(None)

    # edition:cut claude-session code no longer reached
    def _dr_observe(self, wire: dict[str, Any] | None) -> None:
        if self._dr is not None:
            try:
                self._dr.observe(wire)
            except Exception:  # noqa: BLE001
                pass
    # edition:end

    def _dr_finish(self, message: Any) -> None:
        """A real turn has ended and its answer stands. Starts the check in the background."""
        record, self._dr = self._dr, None
        if record is None:
            return
        if getattr(message, "is_error", False) or not record.has_work:
            return  # an error is handled by the retry machinery; with no work done there is nothing to report on
        asyncio.create_task(self._dr_remember_method(record))
        if os.environ.get("CAROLINE_NO_DELIVERY_CHECK") == "1":
            return
        asyncio.create_task(self._dr_check(record))

    async def _dr_remember_method(self, record: delivery_report.TurnRecord) -> None:
        """Method memory (app/method_memory.py): a finished turn's way of doing its task, saved by the code."""
        from app.method_memory import remember_method

        await remember_method(record.user_text, list(record.work.trace), record.delivered_transcript(), self.tab_id)

    REPEAT_WINDOW_S = 180

    def _recent_repeat_of(self, text: str) -> bool:
        """True when `text` only repeats something the user was shown in the last REPEAT_WINDOW_S seconds (the same burst of
        messages -- not a routine report that looks like the previous one an hour ago). What this very turn said while it
        worked does not count: a turn's closing summary restates its own progress remarks, and hiding it left the user's
        task without any answer (2026-11-25, live: the closing reply of an asphalt-and-sky task was dropped as a repeat)."""
        if getattr(self, "headless", False):
            return False
        try:
            from app import dialogue_log

            cutoff = (time.time() - self.REPEAT_WINDOW_S) * 1000
            turn_start = getattr(self, "current_turn_started_at_ms", None) or float("inf")
            recent = [e["text"] for e in dialogue_log.read_entries(self.workspace_dir, self.tab_id)
                      if e.get("role") == dialogue_log.ASSISTANT and e.get("kind") in (dialogue_log.SHOWN, dialogue_log.REPORT)
                      and cutoff <= e.get("ms", 0) < turn_start]
            return bool(recent) and delivery_report.is_duplicate(text, recent[-6:])
        except Exception:  # noqa: BLE001
            return False

    REPEAT_JUDGE_WINDOW_S = 60.0

    async def _says_nothing_new(self, text: str, window_s: float | None = None) -> bool:
        """For a message of an internal turn that closely follows a reply (or while a newer message of the user
        waits): does it only repeat, in other words, what he was just shown (reply.repeat.check)?"""
        if getattr(self, "headless", False):
            return False
        try:
            from app import dialogue_log
            from app.microagents.reply_repeat_check import says_nothing_new

            window = window_s or (600.0 if getattr(self, "_held_user_messages", None) else self.REPEAT_JUDGE_WINDOW_S)
            cutoff = (time.time() - window) * 1000
            recent = [e["text"] for e in dialogue_log.read_entries(self.workspace_dir, self.tab_id)
                      if e.get("role") == dialogue_log.ASSISTANT and e.get("kind") in (dialogue_log.SHOWN, dialogue_log.REPORT)
                      and e.get("ms", 0) >= cutoff]
            return bool(recent) and await says_nothing_new("\n\n".join(recent[-4:]), text)
        except Exception:  # noqa: BLE001
            return False

    def _owe_content(self) -> None:
        """A check found that the user did not get content the turn owed (the delivery-completeness note, the post-turn
        verdict "up"): the turn that answers it is told by this mark that its reply is that content, never a repeat."""
        self._content_owed = True

    def _take_owed_content(self, is_real_user: bool, new_turn: bool) -> None:
        """Called by every submit, on both engines: a new turn starts unmarked; an internal note that a check asked for
        marks the turn it starts or joins."""
        if new_turn:
            self._turn_owes_content = False
        if not is_real_user and self.__dict__.pop("_content_owed", False):
            self._turn_owes_content = True

    def _shows_new_draft(self, text: str) -> bool:
        """True when `text` shows a draft (a quoted run) that no message of the last day showed: a draft is new content
        even when it is made of words the user was just shown."""
        from app import dialogue_log
        from app.own_identity_gate import shows_new_draft

        return shows_new_draft(text, dialogue_log.shown_texts(self.workspace_dir, self.tab_id, 24 * 3600))

    async def _only_repeats(self, text: str, real_user_turn: bool) -> bool:
        """Whether a reply is withheld as a repeat of what the user was just shown. Never the answer to the user's own
        message, never the content a check found missing, never a draft not shown yet (2026-12-10, live: a letter the
        owner dictated in three points was written three times and withheld every time, because the acknowledgements of
        those points had the same words, while the completeness check kept asking for it). Equal words alone do not
        make a repeat: they are only a reason to ask reply.repeat.check, which knows a draft is new."""
        if real_user_turn or getattr(self, "headless", False):
            return False
        if getattr(self, "_turn_owes_content", False):
            log_event("engine", "repeat_check_skipped_owed_content", tab_id=self.tab_id)
            return False
        try:
            if self._shows_new_draft(text):
                log_event("engine", "repeat_check_skipped_new_draft", tab_id=self.tab_id)
                return False
        except Exception:  # noqa: BLE001
            pass
        if self._recent_repeat_of(text):
            return await self._says_nothing_new(text, window_s=self.REPEAT_WINDOW_S)
        return await self._says_nothing_new(text)

    async def _without_repeated_reminders(self, text: str, real_user_turn: bool) -> str:
        """`text` without reminders of questions already waiting (app/open_questions.py); "" when nothing is left."""
        if getattr(self, "headless", False):
            return text
        if getattr(self, "_turn_owes_content", False):
            # The content a check found missing is shown whole: the reminder judge cut the body out of an unquoted
            # letter, judging its paragraphs one by one (2026-12-10).
            log_event("engine", "reminder_check_skipped_owed_content", tab_id=self.tab_id)
            return text
        try:
            from app.open_questions import without_repeated_reminders

            asked = (getattr(self, "last_real_user_question", "") or "") if real_user_turn else ""
            left = await without_repeated_reminders(self.workspace_dir, self.tab_id, text, asked)
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "open_question_check_failed", tab_id=self.tab_id, error=str(exc)[:200])
            return text
        if left != text:
            log_event("engine", "repeated_reminder_removed", tab_id=self.tab_id, text=text[:300], left=left[:300])
        return left

    def _dr_earlier_messages(self, record: delivery_report.TurnRecord) -> list[str]:
        """What the user has already been shown: this turn's messages and the recent ones from the exact dialogue record
        (reports included) -- a report must not say again what is there."""
        from app import dialogue_log

        texts = list(record.delivered)
        try:
            cutoff = (time.time() - EARLIER_WINDOW_S) * 1000
            logged = [e["text"] for e in dialogue_log.read_entries(self.workspace_dir, self.tab_id)
                      if e.get("role") == dialogue_log.ASSISTANT and e.get("kind") != dialogue_log.WITHHELD and e.get("ms", 0) >= cutoff]
            texts = logged[-10:] + [t for t in texts if t not in logged]
        except Exception:  # noqa: BLE001
            pass
        return texts

    async def _dr_check(self, record: delivery_report.TurnRecord) -> None:
        try:
            from app.small_model_engine import verify_delivery

            earlier = self._dr_earlier_messages(record)
            report = await verify_delivery(
                record.user_text, list(record.work.trace), record.delivered_transcript(), self.tab_id, "\n---\n".join(earlier[-6:]),
            )
            if not report:
                return
            if delivery_report.is_duplicate(report, earlier):
                log_event("engine", "delivery_report_skipped_duplicate", tab_id=self.tab_id, report=report[:300])
                return
            log_event("engine", "delivery_report_sent", tab_id=self.tab_id, delivered=len(record.delivered), report=report[:300])
            wire = {"type": "assistant", "message": {"content": [{"type": "text", "text": report}]}}
            await self.send({"type": "sdk_message", "message": wire, "isVoice": False, "isDeliveryReport": True})
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "delivery_report_failed", tab_id=self.tab_id, error=str(exc)[:200])

    async def _check_refusal_and_maybe_retry(self) -> None:
        """Per explicit instruction (2026-10-12): a separate concern from
        _check_permission_guard (that one is about a missing user APPROVAL;
        this one is about the assistant itself voluntarily declining the
        user's actual task, on its own judgment -- a real incident the same
        day: declining to modify/deploy its own permission-control code
        unsupervised). Runs once, right after a real user turn finishes
        with real visible text (see the ResultMessage call site and
        _turn_last_visible_text's own docstring).

        On a confirmed decline, automatically retries the SAME task once
        through the SW-subscription small-model path (_start_small_model_
        turn) -- a one-off hand-off for this task only, per explicit
        instruction: no persisted chat_mode change, nothing reverted
        afterward because nothing was changed. The declined Claude reply
        the user already saw is left exactly as sent (not hidden) -- the
        small-model's own answer simply follows it as a normal new turn.

        Fail-open on any error/timeout/malformed response, same philosophy
        as every other microagent check here: an infrastructure hiccup must
        never be mistaken for a decline."""
        text = self._turn_last_visible_text
        self._turn_last_visible_text = None
        if not text:
            return
        task = (self.last_real_user_question or "").strip()
        if not task:
            return
        from app.plugins.voice_api import check_refusal_guard

        try:
            result = await check_refusal_guard(task, text)
        except Exception as exc:
            log_event("engine", "check_refusal_guard_failed", tab_id=self.tab_id, error=str(exc))
            return
        if result is None or not result["declined"]:
            return
        log_event("engine", "refusal_guard_retrying_via_sw", tab_id=self.tab_id, reason=result["reason"])
        self._start_small_model_turn(task, [], True, self.turn_is_voice)
