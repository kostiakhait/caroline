"""A question waiting for the user's answer is not repeated at him (2026-11-30).

A reminder of it never goes along with a message on another matter. On its own it is shown at most once per interval
(Settings, default 2 hours). What counts as a reminder is judged by reply.question.check; the rest is code."""

from __future__ import annotations

import re
import time

from app import dialogue_log, notification_policy
from app.microagents.reply_repeat_check import reminder_paragraphs

LOOK_BACK_ENTRIES = 30


def _earlier(entries: list[dict], since_ms: float) -> str:
    lines = []
    for e in entries:
        shown = e.get("role") == dialogue_log.USER or e.get("kind") in (dialogue_log.SHOWN, dialogue_log.REPORT)
        if shown and e.get("ms", 0) >= since_ms:
            lines.append(("USER: " if e.get("role") == dialogue_log.USER else "ASSISTANT: ") + e["text"][:800])
    lines = lines[-LOOK_BACK_ENTRIES:]
    return "\n".join(lines) if any(line.startswith("ASSISTANT: ") for line in lines) else ""


async def without_repeated_reminders(workspace_dir: str, tab_id: str, text: str, asked: str = "") -> str:
    """`text` without the reminders that may not be shown; "" when nothing of it may. `asked` is the user's message
    being answered, "" for a message of the assistant's own."""
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", text.strip()) if p.strip()]
    if not paragraphs or (asked and len(paragraphs) == 1):
        return text
    # A message that shows a draft not shown before asks about it for the first time: nothing in it is a reminder
    # (2026-12-10: "Send it in your name?" under a new letter was cut out as a reminder, judged apart from the draft).
    from app.own_identity_gate import shows_new_draft

    if shows_new_draft(text, dialogue_log.shown_texts(workspace_dir, tab_id, 24 * 3600)):
        return text
    entries = dialogue_log.read_entries(workspace_dir, tab_id)
    now = time.time()
    from app import owner_settings
    look_back_s = float(owner_settings.get(workspace_dir, "questions.remind_for_days")) * 24 * 3600
    earlier = _earlier(entries, (now - look_back_s) * 1000)
    if not earlier:
        return text
    found = await reminder_paragraphs(earlier, asked, paragraphs)
    # A draft is never cut out of a message: it is what the question is about.
    found = [n for n in found if not any(line.lstrip().startswith(">") for line in paragraphs[n - 1].splitlines())]
    if not found:
        return text
    if len(found) < len(paragraphs):
        return "\n\n".join(p for n, p in enumerate(paragraphs, 1) if n not in found)
    if asked:
        return text  # the user's message always gets its answer
    minutes = notification_policy.load(workspace_dir)["question_reminder_minutes"]
    recent = _earlier(entries, (now - minutes * 60) * 1000)
    if recent and len(await reminder_paragraphs(recent, "", paragraphs)) == len(paragraphs):
        return ""
    return text
