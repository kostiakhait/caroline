"""The CLI's own words (an "API Error: ..." line, a <synthetic> message) are a status, never Caroline's reply (owner's rule, 2026-12-13)."""
from types import SimpleNamespace

from app.chat_session_shared import IMAGE_REMOVED_PATTERN, TextBlock, cli_own_text
from app import transcript_journal


def _msg(text, model="claude-haiku-5-5"):
    return SimpleNamespace(content=[TextBlock(text=text)], model=model)


def test_api_error_line_is_the_clis_own():
    t = "API Error: an image in the conversation could not be processed and was removed. Re-read the file with a different approach if you still need it."
    assert cli_own_text(_msg(t)) == t
    assert IMAGE_REMOVED_PATTERN.search(t)


def test_synthetic_message_is_the_clis_own():
    assert cli_own_text(_msg("No response requested.", model="<synthetic>"))


def test_a_reply_is_not():
    assert cli_own_text(_msg("Доброе утро! Пришло важное письмо.")) is None
    assert cli_own_text(_msg("I saw an API Error: in the log, here is why")) is None


def test_journal_drops_it():
    assert transcript_journal._NOISE_PREFIXES and any("API Error:" == p for p in transcript_journal._NOISE_PREFIXES)
