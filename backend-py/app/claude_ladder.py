"""The model ladder of a Claude tab: a turn starts on Haiku, or higher when the start-rung advice
(app/rung_advice.py) says the matter needs it; when an outside verifier
(the cascade's own, small_model_engine.verify_claude_attempt) finds the attempt did not finish
the task, the same session goes on with Sonnet, and only if that fails too, with Opus.

Same idea as the sw cascade (nano -> mini -> Sonnet -> Opus), carried onto the Claude CLI:
one long-lived session, so the next rung sees everything the previous one did and said --
the model is switched with the SDK's set_model, nothing is replayed. What a rung says is
held back until the verifier has ruled on it, so the user reads only the answer that
passed (or the top rung's).

This module is the turn's state and the pure parts (what to hold, what the verifier is
shown, what the next rung is told); the wiring into the message loop is in
chat_session_mixins/ladder.py. Unset model override means "ladder"; a model chosen in the
settings pins that model and turns the ladder off."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

# The CLI's family aliases (subscription_mode.CLAUDE_MODEL_ALIASES), cheapest first.
RUNGS: tuple[str, ...] = ("haiku", "sonnet", "opus")
# Tool results longer than this are cut in the verifier's trace (it only needs to see what happened).
TRACE_RESULT_CHARS = 4500
TRACE_LINES_KEPT = 40
NO_UPDATE_SENTINEL = "[[NO_UPDATE]]"
# A model switch makes the whole context be written to the cache again at the new model's price (~12x a cache
# read), so a hot cache is not given up for a short turn. The cache lives about this long without a request.
CACHE_TTL_S = 300
# Calls made on the raised rungs after which going back down pays for the rewrite (a turn is ~12 calls).
DESCEND_MIN_CALLS = 6
# A turn that is going round in circles is handed to the top rung without waiting for its end (2026-11-28: a turn on a
# simple matter -- grass showing through asphalt -- made 39 calls and 8 restarts of the game in 14.7 minutes on Sonnet,
# one failed tool call, and no verdict was ever asked because the turn had not ended). Any one of these raises it:
STALL_FAILURES = 4                 # tool calls that came back as failures
STALL_REPEATS = 6                  # the same tool called this many times (an attempt-and-check loop) ...
STALL_REPEAT_AFTER_S = 240         # ... after at least this long
STALL_LONG_S = 480                 # a turn this long, with at least STALL_LONG_CALLS calls, and a failure or a loop in it
STALL_LONG_CALLS = 25
# The top rung has nobody above it: a turn there is ended when it only repeats calls that have already failed (2026-12-19, SW: the
# strongest model made the same failing calls 400 times and only a person's stop ended it). Hard work with failures in it goes on:
# any call that works starts the count again, and a new call is not a repeat.
STUCK_REPEATS = 8
# What a tool result that did not work looks like (its first lines only).
_FAILED_RESULT = re.compile(
    r'"ok"\s*:\s*false|\btimed out\b|\bunknown command\b|\bHTTP [45]\d\d\b|^\s*error\b|\bnot found\b|\bis outside the project\b'
    r'|\bis not running\b|\bwas stopped\b|\bis a binary file\b|\bfailed\b|\bcannot\b',
    re.IGNORECASE,
)


def result_failed(block: dict[str, Any]) -> bool:
    """Whether a tool_result block reports a failure: the tool's own flag, or the words a failed call answers with."""
    if block.get("is_error"):
        return True
    return bool(_FAILED_RESULT.search(_result_text(block.get("content"))[:400]))


@dataclass
class LadderTurn:
    """One turn's walk up the ladder. `active` until the turn is settled (the verdict was
    "done", or the top rung answered)."""

    user_text: str
    rung: int = 0
    # Where the turn started: the advice of app/rung_advice.py, 0 without one.
    start_rung: int = 0
    # A real user's message (not an internal note): only these go to the rung history.
    real_user: bool = False
    active: bool = True
    held: list[dict[str, Any]] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    open_calls: dict[str, tuple[str, str]] = field(default_factory=dict)
    escalations: list[str] = field(default_factory=list)
    # Model calls made in this turn (all rungs), for may_descend.
    calls: int = 0
    # The turn's progress, for stall_reason: when it began, how many tool calls failed, how often each call (a tool with the
    # same arguments) was made.
    began_at: float = field(default_factory=time.monotonic)
    failures: int = 0
    tool_counts: dict[str, int] = field(default_factory=dict)
    # For stuck_reason: the calls that failed since one last worked, and how many times one of them was made again and failed.
    failed_calls: set[str] = field(default_factory=set)
    failed_repeats: int = 0
    # The same calls by tool: the tool's name -> what its last failure answered, for the stop report (gave_up_text).
    failed_errors: dict[str, str] = field(default_factory=dict)
    # Why the top rung was stopped (stuck_reason); the turn's result then ends it with a report to the user (ladder.py).
    gave_up: str = ""
    # Tools this rung looked up (describe_tool) and tools it really called, for unused_lookup.
    described: set[str] = field(default_factory=set)
    called: set[str] = field(default_factory=set)
    # Set once the stall guard has raised this turn to the top rung (it is raised only once).
    stalled: bool = False
    # The stall guard climbs one rung at a time instead of straight to the top (2026-12-18, the owner's order: a looping cheap
    # model went straight to the most expensive one, 90% of a mail check's cost); every ladder turn of a tab does.
    stall_step: bool = False
    # The verifier asked this rung to finish what it left (once per rung, cheaper than a rung up).
    retried: bool = False
    # The ladder this turn climbs, cheapest first: Claude's family aliases, or the Codex models app/codex_rungs.py chose.
    rungs: tuple[str, ...] = RUNGS
    # Codex only: the stall guard interrupted the turn to go on with the top model; its result starts that (ladder.py).
    restart_note: str = ""
    # What holds this turn's model (app/task_model.py): its task or the dialogue. Then `rungs` is the held model, with the
    # strongest above it while the task's one raise is not spent.
    hold: Any = None
    # The turn only hands a task out, or takes one in: the work itself is an executor's, so there is nothing here for the
    # checker to find unfinished.
    handed: bool = False

    @property
    def model(self) -> str:
        return self.rungs[self.rung]

    @property
    def is_top(self) -> bool:
        return self.rung >= len(self.rungs) - 1

    def observe(self, wire: dict[str, Any]) -> None:
        """Records the real tool calls and their results of this rung, for the verifier."""
        content = _wire_content(wire)
        if not isinstance(content, list) or wire.get("parent_tool_use_id"):
            return
        if wire.get("type") == "assistant":
            self.calls += 1
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and wire.get("type") == "assistant":
                args = json.dumps(block.get("input") or {}, ensure_ascii=False, default=str)
                short = str(block.get("name")).rsplit("__", 1)[-1]
                wanted = str((block.get("input") or {}).get("name") or "")
                if short == "describe_tool" and wanted:
                    self.described.add(wanted)
                else:
                    self.called.add(wanted if short == "call_tool" else short)
                self.open_calls[str(block.get("id"))] = (str(block.get("name")), args[:600])
                # A repeat is the same tool with the same arguments (2026-12-18: eleven mailboxes listed one by one counted as
                # a loop, and a working turn was raised to a dearer model).
                key = f"{block.get('name')} {args[:600]}"
                self.tool_counts[key] = self.tool_counts.get(key, 0) + 1
            elif block.get("type") == "tool_result" and wire.get("type") == "user":
                name, args = self.open_calls.pop(str(block.get("tool_use_id")), ("?", "{}"))
                if result_failed(block):
                    self.failures += 1
                    if name != "?":
                        made = f"{name} {args}"
                        self.failed_repeats += made in self.failed_calls
                        self.failed_calls.add(made)
                        self.failed_errors[_tool_label(name, args)] = _first_line(_result_text(block.get("content")))
                else:
                    self._worked()
                self.trace.append(f"- {name}({args}) -> {_result_text(block.get('content'))[:TRACE_RESULT_CHARS]}")
        del self.trace[:-TRACE_LINES_KEPT]

    def _worked(self) -> None:
        self.failed_calls = set()
        self.failed_repeats = 0
        self.failed_errors = {}

    def stuck_reason(self) -> str:
        """Why the top rung's turn is to be ended ("" when it is not): it only repeats calls that have already failed."""
        if not self.is_top or not self.active or self.gave_up or self.failed_repeats < STUCK_REPEATS:
            return ""
        return f"{self.failed_repeats} repeats of calls that had already failed, none working in between"

    def unused_lookup(self) -> str:
        """Why an attempt that nobody is waiting on (a reminder, a report) did not do its work: it looked up how to use a tool and
        used none of those it looked up (2026-12-14: a mail report opened the mail tool, never called it, answered "the mailboxes
        were not looked at", and the checker let that through). "" otherwise."""
        if self.real_user or not self.described or self.described & self.called:
            return ""
        return f"it looked up {', '.join(sorted(self.described))} and never called it, so the work that needs it was not done"

    def should_hold(self, wire: dict[str, Any]) -> bool:
        """What waits for the verdict: the result, and the assistant's own text the attempt may end with. Tool work
        (tool_use messages, tool results) goes through, so the tab shows it is working, and so does a line said
        together with a tool call: the turn goes on, so it is a line between calls, not the answer (see calls_a_tool)."""
        if wire.get("type") == "result":
            return True
        if wire.get("type") != "assistant" or wire.get("parent_tool_use_id") or calls_a_tool(wire):
            return False
        return bool(visible_text(wire))

    def stall_reason(self, now: float | None = None) -> str:
        """Why this turn counts as going round in circles ("" when it does not, or when it cannot be raised any more): too
        many failed tool calls, the same tool called again and again for a while (the edit-restart-look loop), or a long turn
        that has failures or such a loop in it."""
        if self.is_top or self.stalled or not self.active:
            return ""
        elapsed = (time.monotonic() if now is None else now) - self.began_at
        repeats = max(self.tool_counts.values(), default=0)
        looping = repeats >= STALL_REPEATS
        if self.failures >= STALL_FAILURES:
            return f"{self.failures} tool calls failed in {elapsed / 60:.0f} min"
        if looping and elapsed >= STALL_REPEAT_AFTER_S:
            tool = max(self.tool_counts, key=lambda k: self.tool_counts[k]).split(" ", 1)[0]
            return f"{tool} called {repeats} times with the same arguments in {elapsed / 60:.0f} min without the task finishing"
        if elapsed >= STALL_LONG_S and self.calls >= STALL_LONG_CALLS and (self.failures or looping):
            return f"{self.calls} calls in {elapsed / 60:.0f} min with {self.failures} failures"
        return ""

    def raise_to_top(self, reason: str) -> None:
        """The stall guard's step: straight to the top rung, in the middle of the turn. What the lower rung did stays in the
        session; what it held back is kept for the end of the turn (the top rung's turn is not judged)."""
        self.escalations.append(f"{self.model}: stalled ({reason})")
        self.rung = len(self.rungs) - 1
        self.stalled = True
        self._worked()      # the new rung's own repeats count from nothing

    def raise_after_stall(self, reason: str) -> None:
        """The stall guard's step: to the top (raise_to_top), or one rung up when stall_step is set -- then the new rung gets
        a fresh window (time, failures, repeats) to show it is stuck too before the next step."""
        if not self.stall_step:
            self.raise_to_top(reason)
            return
        self.escalations.append(f"{self.model}: stalled ({reason})")
        self.rung = min(self.rung + 1, len(self.rungs) - 1)
        self.began_at = time.monotonic()
        self.failures = 0
        self.tool_counts = {}
        self._worked()
        self.stalled = self.is_top

    def retry_rung(self, note: str) -> None:
        """The same model goes on, told what is missing: the attempt's work stays in the session, its reply is not shown."""
        self.escalations.append(f"{self.model}: retry, {note}")
        self.retried = True
        self.held = []
        self.open_calls = {}

    def next_rung(self, note: str) -> None:
        self.escalations.append(f"{self.model}: {note}")
        self.rung += 1
        self._worked()
        self.retried = False
        self.held = []
        self.trace = []
        self.open_calls = {}
        self.described = set()
        self.called = set()


def calls_a_tool(wire: dict[str, Any] | None) -> bool:
    """An assistant message of the turn itself that calls a tool. The turn goes on after it, so the text said before it
    was a line between calls (what she is doing now), not the answer the verifier judges: it goes out at once
    (ladder.py, _ladder_release_lines_between_calls). Only the text an attempt ends with waits for the verdict.
    Measured 2026-12-05 in the Ferret constructor, a novice session of 5 steps: every line of a lower rung waited for
    the end of its attempt, and the person heard nothing for 40-272 s at the start of every step."""
    if not wire or wire.get("type") != "assistant" or wire.get("parent_tool_use_id"):
        return False
    content = _wire_content(wire)
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content)


def rung_index(model: str | None, rungs: tuple[str, ...] = RUNGS) -> int | None:
    return rungs.index(model) if model in rungs else None


def main_rung(count: int) -> int:
    """The rung a session with no model of its own yet starts on: one below the top (the advice is never shown the top
    either, 2026-11-05), the bottom on a ladder of one or two."""
    return max(count - 2, 0) if count > 2 else 0


def start_rung(advised: int | None, clearly_simple: bool, current: int | None, floor: int, count: int) -> int:
    """Where a turn starts (the owner, 2026-12-31: «убрать ВЕЗДЕ автопереключение основной лестницы на слабую модель и
    переключать только принудительно микроагентом при заведомо простых задачах; в целом оставлять текущую модель»).

    The turn stays on the session's current model (a session without one: main_rung). The advice may raise it; it takes
    it down only when it judged the message clearly simple. No advice (an internal note, an agent's round, a failed
    advice) keeps the model. Never below `floor` (an agent's lowest model, a refusal's floor), never past the top."""
    base = current if current is not None else main_rung(count)
    if advised is None or (advised < base and not clearly_simple):
        target = base
    else:
        target = advised
    return min(max(target, floor, 0), count - 1)


def may_descend(cache_cold: bool, real_user: bool, raised_calls: int) -> bool:
    """Whether a turn may start on a cheaper rung than the one the session is on. When the cache has gone cold
    the rewrite is due anyway, so the cheapest rung is free. On a hot cache only a real user's message goes down,
    and only after the raised rungs did a turn's worth of work; internal notes (a check, a reminder, a
    greeting: one or two calls) keep the model they find."""
    return cache_cold or (real_user and raised_calls >= DESCEND_MIN_CALLS)


def _wire_content(wire: dict[str, Any]) -> Any:
    """The content of a wire message; `message` may be a plain string (a user note), then there are no blocks."""
    message = wire.get("message")
    return message.get("content") if isinstance(message, dict) else None


def visible_text(wire: dict[str, Any]) -> str:
    content = _wire_content(wire)
    if not isinstance(content, list):
        return ""
    return "\n".join(
        b.get("text", "") for b in content
        if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip()
    )


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


def candidate_text(turn: LadderTurn, result_text: str | None) -> str:
    """The reply under judgement: the result message's own text, else the last text the
    assistant held back."""
    if result_text and result_text.strip():
        return result_text.strip()
    for envelope in reversed(turn.held):
        text = visible_text(envelope.get("message") or {})
        if text:
            return text
    return ""


# A question, or the yes/send word named in quotes, after the draft.
_ASKS_FOR_A_WORD = re.compile(r"[?？]|[«\"“'](?:да|yes|ок|ok|отправляй|отправить|шли|send(?: it)?)[»\"”'.!,]", re.IGNORECASE)


def awaits_user(candidate: str) -> bool:
    """A reply that shows a draft (a quoted block) and ends with a question to the user is a finished turn: it waits
    for the owner's word. Judging it as unfinished work threw such drafts away and handed the turn to a stronger model
    that then acted on a yes the owner had given before the draft existed (2026-11-20)."""
    text = (candidate or "").strip()
    lines = text.splitlines()
    quoted = [i for i, line in enumerate(lines) if line.lstrip().startswith(">")]
    if not quoted:
        return False
    if text[-1] in "?？":
        return True
    # Or what follows the draft asks for the word itself (2026-11-27, live: 'Отправляю после вашего «да».' was judged
    # unfinished and the turn was handed to a stronger model for another minute).
    return bool(_ASKS_FOR_A_WORD.search("\n".join(lines[quoted[-1] + 1:])))


def blanks_note(candidate: str) -> str:
    """What is wrong with a reply that shows a draft with blanks in it ("" when there are none): decided by code, no
    model is asked (2026-11-27, tab 1)."""
    from app.own_identity_gate import draft_placeholders

    blanks = draft_placeholders(candidate or "")
    if not blanks:
        return ""
    return (f"the draft shown to the user still has blanks in it ({', '.join(blanks[:5])}). Write the draft in the user's own "
            "words, with only the points the user asked for; fill each blank from what the user said, or, if it is not "
            "known, do not show a draft at all and ask that one question")


def needs_verdict(turn: LadderTurn, candidate: str, is_error: bool) -> bool:
    """False for what has nothing to judge: the top rung (nobody is left to hand it to), an
    error result, a deliberately silent internal turn, and a draft that waits for the user's yes."""
    if turn.is_top or is_error or turn.handed:
        return False
    return NO_UPDATE_SENTINEL not in candidate and not awaits_user(candidate)


def continuation_note(turn: LadderTurn, missing: str) -> str:
    """What the next rung is told, as a message of its own in the same session. The user has
    not seen the previous rung's draft."""
    return (
        f"[Internal: an automatic check found that the previous attempt at the user's request did not finish the "
        f"task: {missing or 'it is incomplete'}. The user has NOT seen that attempt's reply. Everything the previous "
        f"attempt did and said is above. Do the remaining work yourself now, with your tools, and answer the user "
        f"directly -- do not mention this note or the previous attempt.]"
    )


def ladder_enabled(model_override: str | None, engine_kind: str, setting: Any = True) -> bool:
    """The ladder runs for the Claude and the Codex (openai) engines when no model is pinned for that provider (and it
    has not been switched off). Codex's rungs are its own models, chosen by app/codex_rungs.py (2026-11-28)."""
    return engine_kind in ("claude", "openai") and not model_override and setting is not False


# The stop report (gave_up_text): how many tools it names, and how much of each one's error.
GAVE_UP_TOOLS = 6
GAVE_UP_ERROR_CHARS = 200


def gave_up_text(turn: LadderTurn) -> str:
    """What the user is told when the top rung was stopped (stuck_reason): that the task is stopped, and why -- the tools that
    kept failing and what each answered (owner, 2026-12-23: a task either goes on, openly and with the narrator, or stops with a
    report of why it did not work; live the reason was lost access to the tools: the notes answered 502). Translated on the way
    out like any other reply, and never withheld (ladder.py)."""
    items = list(turn.failed_errors.items())[-GAVE_UP_TOOLS:]
    why = "\n".join(f"- {tool}: {error[:GAVE_UP_ERROR_CHARS] or 'failed'}" for tool, error in items)
    return (
        "I stopped this task without finishing it: the tools it needs kept failing, and trying them again did not help.\n"
        + (f"What failed:\n{why}\n" if why else "")
        + "Do not count on the task as done. Tell me when to try again."
    )


def _tool_label(name: str, args: str) -> str:
    """The tool's own name: call_tool's `name` argument, otherwise the name without its mcp__server__ prefix."""
    short = name.rsplit("__", 1)[-1]
    if short == "call_tool":
        try:
            wanted = (json.loads(args) or {}).get("name")
        except (ValueError, AttributeError):
            wanted = None
        if wanted:
            return str(wanted)
    return short


def _first_line(text: str) -> str:
    return next((line.strip() for line in (text or "").splitlines() if line.strip()), "")


def restart_note(reason: str) -> str:
    """What the top rung is told when the stall guard stopped a Codex turn half-way (Codex cannot change the model
    inside a running turn, so the turn is interrupted and goes on with a stronger model in the same thread)."""
    return (
        f"[Internal: the previous attempt at the user's request was stopped half-way because it was going round in "
        f"circles: {reason}. The user has NOT seen that attempt's reply. Everything it did and said is above. Do the "
        f"remaining work yourself now, with your tools, and answer the user directly -- do not mention this note or the "
        f"previous attempt.]"
    )


# An internal turn's text (an agent's round, a reminder, a bus note) for the checker: it is cut here, the start kept.
INTERNAL_TEXT_CHARS = 30000


def internal_text_of(message: dict[str, Any]) -> str:
    """The text of an internal turn (one nobody typed: an agent's round, a reminder, a bus note) without its machine mark --
    what the turn is asked to do, for the checker and for the turn's lowest rung (plan 1e: an agent's round was judged
    against "(no text)", user_text_of drops marked blocks)."""
    from app.history import SYNTHETIC_TURN_MARKER

    content = (message.get("message") or {}).get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        text = block.get("text", "") if isinstance(block, dict) and block.get("type") == "text" else ""
        if text and not text.startswith("[Sent:"):
            parts.append(text.replace(SYNTHETIC_TURN_MARKER, "").strip())
    return "\n".join(p for p in parts if p)[:INTERNAL_TEXT_CHARS]


def floor_rung(names: "list[str | None]", rungs: tuple[str, ...]) -> int:
    """The lowest rung index the given model names ask for (Claude's family names, cheapest first in RUNGS); on another
    ladder (Codex) the same place counted from the bottom, never past its top."""
    wanted = [RUNGS.index(n) for n in names if n in RUNGS]
    return min(max(wanted, default=0), len(rungs) - 1)


def user_text_of(message: dict[str, Any]) -> str:
    """The user's own words in a queued SDK input message (without the [Sent: ...] line and
    machine-marked blocks)."""
    content = (message.get("message") or {}).get("content")
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        text = block.get("text", "") if isinstance(block, dict) and block.get("type") == "text" else ""
        if text and not text.startswith("[Sent:") and not text.startswith("⁣"):
            parts.append(text)
    return "\n".join(parts)
