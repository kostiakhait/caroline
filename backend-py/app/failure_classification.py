"""Ports the failure-classification regexes and pure matching logic from
backend/src/server.ts (lines ~203-320) -- hard-won, incident-driven
knowledge accumulated over months, ported near-verbatim (the actual
patterns are correct, tested-by-fire knowledge, not re-derived from a
summary). Deliberately pure/stateless here (no ChatSession access, no I/O)
so this piece is safe to unit-test in isolation; the STATEFUL orchestration
(which classification triggers which recovery action, restart-budget
bookkeeping, connState transitions) lives in chat_session.py, which calls
into these functions.
"""

from __future__ import annotations

import re

# --- classifier refusal -----------------------------------------------------
# The SDK's own classifier occasionally refuses with wording that suggests
# session-level poisoning ("Start a new session to continue"), but a
# same-session resubmit of the identical request was confirmed live to
# succeed -- a transient, request-scoped false positive, not real session
# corruption.
CLASSIFIER_REFUSAL_PATTERN = re.compile(r"can't help with this\.\s*Start a new session to continue", re.IGNORECASE)
_CLASSIFIER_REFUSAL_CATEGORY_RE = re.compile(r"Details:\s*`?\[([^\]]+)\]", re.IGNORECASE)
# The CLI's current wording (2026-11-27, live): "API Error: Haiku 5.5's safeguards flagged this message. ..."
_SAFEGUARDS_REFUSAL_PATTERN = re.compile(r"^\s*API Error:.*safeguards flagged", re.IGNORECASE | re.DOTALL)


def extract_classifier_refusal_category(text: str) -> str | None:
    m = _CLASSIFIER_REFUSAL_CATEGORY_RE.search(text)
    return m.group(1) if m else None


def is_classifier_refusal(text: str, model: str | None, stop_reason: str | None) -> bool:
    """True for the engine's own report that a safety classifier stopped the request: the synthetic message with
    stop_reason "refusal", or one of its two known wordings. A real model's reply that merely quotes such a text
    (a transcript being read, say) is not one."""
    if model == "<synthetic>" and stop_reason == "refusal":
        return True
    if CLASSIFIER_REFUSAL_PATTERN.search(text or ""):
        return True
    return model in (None, "<synthetic>") and bool(_SAFEGUARDS_REFUSAL_PATTERN.search(text or ""))


# --- billing / balance exhaustion ------------------------------------------
# Primary detection is the SDK's own structured field
# (message.error == "billing_error", checked in chat_session.py directly,
# not here) -- these text patterns are only a catch-block fallback for
# when the failure surfaces as a thrown error before any message is
# yielded.
SW_BALANCE_ERROR_PATTERN = re.compile(r"insufficient_balance|wallet balance is too low", re.IGNORECASE)
ANTHROPIC_BALANCE_ERROR_PATTERN = re.compile(r"credit balance is too low", re.IGNORECASE)


def detect_balance_exhaustion(text: str) -> str | None:
    """Returns "sw", "anthropic", or None."""
    if SW_BALANCE_ERROR_PATTERN.search(text):
        return "sw"
    if ANTHROPIC_BALANCE_ERROR_PATTERN.search(text):
        return "anthropic"
    return None


# --- Claude Code CLI usage-cap message --------------------------------------
# Broadened from an original literal-phrase match after a second real
# message ("You've hit your session limit") slipped through.
CC_CLI_LIMIT_PATTERN = re.compile(r"hit your .*\blimit\b|monthly spend limit|cc_cli_limit_message", re.IGNORECASE)
_LIMIT_UNTIL = (re.compile(r"try again at\s+([0-9]{1,2}(?::[0-9]{2})?\s*[AP]M)", re.IGNORECASE),     # Codex (ChatGPT subscription)
                re.compile(r"resets\s+([^\u00b7\n.]+?)\s*(?:\u00b7|\.|\n|$)", re.IGNORECASE))              # Claude Code


def limit_status_text(text: str, engine: str) -> str:
    """The status bar's text for a usage cap (owner 2026-12-27: the engine's own words, "Error running remote compact
    task: You've hit your usage limit. Upgrade to Pro ...", tell nothing): whose limit it is and when it lifts."""
    who = {"openai": "OpenAI (ChatGPT) subscription", "claude": "Claude subscription"}.get(engine, "AI service")
    what = "monthly spend limit" if re.search(r"monthly spend limit", text or "", re.IGNORECASE) else "usage limit"
    until = next((m.group(1).strip() for m in (p.search(text or "") for p in _LIMIT_UNTIL) if m), "")
    return f"{who} {what} reached" + (f" until {until}" if until else "") + ". Caroline goes on by herself when it lifts."

# --- "Prompt is too long" ----------------------------------------------------
# Root cause: the CLI's own automatic-compaction feature fails outright
# under any env-overridden ANTHROPIC_API_KEY/BASE_URL (every chat source
# except own-anthropic-oauth) with "Not logged in" internally -- it needs
# the real OAuth path. When compaction can't shrink an oversized resumed
# session, the turn fails with this text instead of a real reply.
PROMPT_TOO_LONG_PATTERN = re.compile(r"^Prompt is too long\b", re.IGNORECASE)

# --- tool-use-concurrency session corruption --------------------------------
# Extensive bisection (a real broken transcript, direct claude.exe
# invocation bypassing the SDK) found NO single content anomaly --
# tool_use/tool_result pairing intact, ids matched, no orphans/duplicates.
# Retrying the SAME resume fails identically every time. There is nothing
# to shrink or fork here -- forking would just copy the same broken
# history forward. The only actual recovery is abandoning the session id
# entirely (see chat_session.py's reset_unrecoverable_session).
TOOL_CONCURRENCY_ERROR_PATTERN = re.compile(r"tool use concurrency issues", re.IGNORECASE)

# Stream-level (not an assistant message) sibling of the same failure: a
# tab's stored session id pointing at a .jsonl that no longer exists on
# disk. claude.exe reports this on stderr with the stream just ending,
# never as an assistant message.
SESSION_NOT_FOUND_PATTERN = re.compile(r"No conversation found with session ID", re.IGNORECASE)

# --- standalone "Not logged in" ---------------------------------------------
# Same root cause as PROMPT_TOO_LONG (the CLI's own internal compaction
# call complaining under an env-overridden API key), just without that
# prefix. No recovery action -- suppressed entirely; the account's real
# login state is fine.
NOT_LOGGED_IN_PATTERN = re.compile(r"Not logged in", re.IGNORECASE)
# The subscription's sign-in was refused a new token: the CLI empties its credentials, and only a new sign-in helps.
LOGIN_EXPIRED_PATTERN = re.compile(r"OAuth session expired|could not be refreshed", re.IGNORECASE)

# --- oversized single tool result --------------------------------------------
# claude_agent_sdk's own subprocess transport frames the CLI's NDJSON
# stdout one line at a time and raises SDKJSONDecodeError past its own
# max_buffer_size (ClaudeAgentOptions.max_buffer_size, raised well past the
# SDK's 1MB default -- see chat_session.py's own options_kwargs comment) --
# confirmed live (2026-09-11, again 2026-09-13) as a single large tool
# result (the native Read tool on a full-resolution image, read several in
# a row) crossing it. Distinct from every other pattern here: raising the
# buffer limit prevents the crash, but replaying the SAME request with the
# SAME approach risks hitting it again on a big enough result even past a
# raised limit -- the recovery note for this one specifically has to steer
# the model toward a cheaper approach, not just retry.
OVERSIZED_MESSAGE_PATTERN = re.compile(r"exceeded maximum buffer size", re.IGNORECASE)
