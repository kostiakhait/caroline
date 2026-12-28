"""The final-text gate for sends under the owner's own identity (2026-11-20, explicit order; relaxed 2026-12-02: a soft
permission the owner gave in advance -- app/send_permissions.py -- lets the sends it covers go without the showing).

The owner's rule: whatever goes out under HIS name (his mailboxes, his messengers) goes out only after the FINAL
exact text was shown to him on the screen and he said yes AFTER seeing it. A direct order does not approve it; an edit
he dictated himself does not either -- the edited text is shown again.

Incident (2026-11-20 11:40): a letter to Anita went from his gmail unseen. The ladder verifier threw the draft away as
"unfinished work", so it never reached the window; his angry "ДА..." typed BEFORE the draft existed was counted as the
approval; and the 2026-10-20 "explicit order = approved" shortcut let the send through.

Plain code, no model, except the one yes/no judgement of the user's later messages, which the caller makes with the
existing action.sanction agent. What is "shown" is read from the exact dialogue record (app/dialogue_log.py): only
entries that really reached the window (kind shown or report), never withheld ones or progress notes.
"""

from __future__ import annotations

import html
import re
from typing import Any, Optional

from app import dialogue_log

BODY_KEYS = ("text", "body", "html", "message", "caption", "content")
_TAGS = re.compile(r"<[^>]+>")
_MD = re.compile(r"[*_`#]+")
_QUOTE_MARK = re.compile(r"(?m)^\s*>+ ?")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!>~|])")
_SPACE = re.compile(r"\s+")
SAME_TEXT_WINDOW_MS = 24 * 3600 * 1000


def normalize(text: str) -> str:
    """Comparison form: markup, quote markers, line breaks and case removed. The chat shows a draft as a quote with bold
    labels; the mail carries the bare body -- both must come out the same."""
    text = html.unescape(_TAGS.sub(" ", text or ""))
    text = _QUOTE_MARK.sub("", text)
    text = _ESCAPE.sub(r"\1", text)   # a chat draft escapes "1." as "1\."
    text = _MD.sub("", text)
    return _SPACE.sub(" ", text).strip().lower()


def split_quoted(text: str) -> list[tuple[bool, str]]:
    """Splits a message into (is_quote, chunk) runs; a quote is a run of lines starting with '>'. Quoted runs are the
    draft of an outgoing message and are shown to the user verbatim: the translation layer must not touch them, or the
    window shows a translation of the body while the send carries the original, and the gate can never match."""
    runs: list[tuple[bool, list[str]]] = []
    for line in (text or "").splitlines(keepends=True):
        quoted = line.lstrip().startswith(">")
        if runs and runs[-1][0] == quoted:
            runs[-1][1].append(line)
        else:
            runs.append((quoted, [line]))
    return [(q, "".join(lines)) for q, lines in runs]


def shows_new_draft(text: str, shown: list[str]) -> bool:
    """True when `text` shows a draft (a quoted run) that none of the `shown` messages showed: new content, even when
    it is made of words the user was just shown, and the question under it is asked for the first time (2026-12-10)."""
    drafts = [normalize(chunk) for quoted, chunk in split_quoted(text) if quoted and chunk.strip()]
    if not drafts:
        return False
    seen = [normalize(s) for s in shown]
    return any(not any(draft in s for s in seen) for draft in drafts)


# A blank left in a draft: [вариант], [your name], {date}, ____ (2026-11-27, tab 1: a letter under the owner's name was
# shown to him with "[вариант]" in it, among points he had not asked for). A markdown link and a bare number are not blanks.
_PLACEHOLDER = re.compile(r"\[(?!\d+\])[^\[\]\n]{1,80}\](?!\()|\{[^{}\n]{1,60}\}|_{3,}")


def placeholders_in(text: str) -> list[str]:
    """The blanks left in a text that is about to go out, in the order they stand."""
    return _PLACEHOLDER.findall(_TAGS.sub(" ", text or ""))


def draft_placeholders(reply: str) -> list[str]:
    """The blanks inside the quoted draft(s) of a reply."""
    return [blank for quoted, chunk in split_quoted(reply) if quoted for blank in placeholders_in(chunk)]


def body_of(args: dict[str, Any] | None) -> str:
    """The message body of a send call's arguments (the first body-like argument that is a non-empty string)."""
    for key in BODY_KEYS:
        value = (args or {}).get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def call_text(tool_name: str, args: dict[str, Any] | None) -> str:
    """A send call as the approval judges read it: the tool and every argument, long values cut."""
    lines = [f"tool: {tool_name}"]
    for key, value in (args or {}).items():
        lines.append(f"{key}: {str(value)[:1500]}")
    return "\n".join(lines)


def unanswered_questions(entries: list[dict[str, Any]]) -> list[str]:
    """The assistant's messages on the screen since the user last typed that ask something (the last three)."""
    asking: list[str] = []
    for entry in reversed(entries):
        if entry.get("role") == dialogue_log.USER and not dialogue_log.is_incoming(entry):
            break
        if entry.get("role") != dialogue_log.ASSISTANT or entry.get("kind") not in (dialogue_log.SHOWN, dialogue_log.REPORT):
            continue
        text = entry.get("text") or ""
        if "?" in text or "\uff1f" in text or _has_quote(text):
            asking.append(text)
    return asking[:3][::-1]


def shown_entry(entries: list[dict[str, Any]], body: str) -> Optional[dict[str, Any]]:
    """The latest entry that reached the window and contains the whole body (after normalization): what the assistant
    showed, or a text the owner typed himself (2026-12-17: he wrote the English letter, she showed a Russian rendering,
    the gate found no showing and he had to say yes a second time to a text he had written). His own words are on his
    screen word for word; they are a showing, never an answer: only what he says AFTER them counts as his yes."""
    wanted = normalize(body)
    if not wanted:
        return None
    for entry in reversed(entries):
        own = entry.get("role") == dialogue_log.USER and not dialogue_log.is_incoming(entry)
        shown = entry.get("role") == dialogue_log.ASSISTANT and entry.get("kind") in (dialogue_log.SHOWN, dialogue_log.REPORT)
        if (own or shown) and wanted in normalize(entry.get("text") or ""):
            return entry
    return None


def messages_after(entries: list[dict[str, Any]], shown_ms: int) -> list[str]:
    """What the user typed after the draft was on the screen, oldest first."""
    return [e["text"] for e in entries if e.get("role") == dialogue_log.USER and int(e.get("ms") or 0) > shown_ms]


def _has_quote(text: str) -> bool:
    return any(quoted and chunk.strip() for quoted, chunk in split_quoted(text))


def approval_window(entries: list[dict[str, Any]], body: str, sent_ms: int = 0) -> tuple[Optional[dict[str, Any]], list[str]]:
    """(the latest showing of the body, the user's messages that may answer it).

    A repeat of the SAME text does not take back a yes given to it (2026-11-27, live: the draft was shown, the owner said
    "Да", the same draft was shown again, and the gate counted only what came after the repeat -- twice in a row). So the
    answers count from the earliest showing of this body in the last 24 hours that no OTHER quoted draft came after, and
    never from before the last time this body was actually sent (`sent_ms`): one yes is one send."""
    shown = shown_entry(entries, body)
    if shown is None:
        return None, []
    wanted = normalize(body)
    latest = int(shown.get("ms") or 0)
    first = latest
    position = next(i for i, e in enumerate(entries) if e is shown)
    for entry in reversed(entries[:position]):
        if entry.get("role") != dialogue_log.ASSISTANT or entry.get("kind") not in (dialogue_log.SHOWN, dialogue_log.REPORT):
            continue
        ms = int(entry.get("ms") or 0)
        if ms <= sent_ms or latest - ms > SAME_TEXT_WINDOW_MS:
            break
        text = entry.get("text") or ""
        if wanted in normalize(text):
            first = ms
        elif _has_quote(text):
            break  # another draft stood on the screen: what was said then answered that one
    return shown, messages_after(entries, max(first, sent_ms))


# How many of the user's messages after a shown draft the approval judge reads: enough that a go is still among them
# after he went on to ask why nothing had happened (2026-12-14: it was read from the last three, and fell out).
ANSWERS_JUDGED = 8


def exchange_after(entries: list[dict[str, Any]], shown: dict[str, Any], answers: list[str]) -> list[str]:
    """The judged answers together with what the assistant showed around them, each line with who said it, oldest first.

    2026-12-17, live: to the shown draft the owner answered, the assistant asked "or send it from <number>?", he said
    "Send from <number>" -- and the judge, who saw his words without her question, took his choice for a new demand."""
    users = [i for i, e in enumerate(entries) if e.get("role") == dialogue_log.USER]
    if not answers or len(users) < len(answers):
        return [f"USER: {a}" for a in answers]
    start = users[-len(answers)]
    draft = next((i for i, e in enumerate(entries) if e is shown), start)
    while start - 1 > draft and entries[start - 1].get("role") != dialogue_log.USER:
        start -= 1   # what she added between the draft and his first answer
    lines: list[str] = []
    for entry in entries[start:]:
        text = str(entry.get("text") or "")
        if entry.get("role") == dialogue_log.USER:
            lines.append(f"USER: {text}")
        elif entry.get("role") == dialogue_log.ASSISTANT and entry.get("kind") in (dialogue_log.SHOWN, dialogue_log.REPORT):
            lines.append(f"ASSISTANT: {text[:1500]}")
    return lines


def missing_reason(body: str, shown: Optional[dict[str, Any]], answers: list[str], approved: bool) -> Optional[str]:
    """None when the send may go. Otherwise one sentence for the model, saying exactly what is missing."""
    if not body:
        return None  # nothing textual to compare (a file-only send is the file-transfer guard's business)
    if blanks := placeholders_in(body):
        return (f"the text still has blanks in it ({', '.join(blanks[:5])}). A letter with blanks never goes out: fill each "
                "one with what the user actually said, or ask the user for it in one question, then show the complete final "
                "text and wait for a yes.")
    if shown is None:
        return ("this goes out under the user's own identity and its exact final text has not been shown to the user yet. "
                "Show the user the complete final text (recipient, subject, body) as a markdown blockquote (every line "
                "starting with '> '), in the language it will be sent in, word for word as it will go out; quoted text is "
                "displayed verbatim and never translated. Then end your turn, and send only after the user answers yes to "
                "that text.")
    if not answers:
        return ("the final text was shown, but the user has not answered since. End your turn and wait for the user's "
                "yes; a yes given before the text was shown does not count.")
    if not approved:
        return ("the user's answer after the shown text is not a yes to it. Do not send; do what the user said, and if "
                "the text changes, show the new final text again and wait for a yes.")
    return None
