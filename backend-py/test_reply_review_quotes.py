"""The reply editor may not turn the user's answer into another message or drop what it quotes."""

from app.microagents import reply_review_check
from app.plugins.voice_api import loses_quote

SENT = "This is the text that went out:\n\n> Hi both,\n>\n> Could you give me a status update?\n>\n> Thank you"


def test_dropping_the_introduction_or_the_quote_marks_is_refused():
    assert loses_quote(SENT, "Hi both,\n\nCould you give me a status update?\n\nThank you")
    assert loses_quote(SENT, "> Hi both,\n>\n> Could you give me a status update?\n>\n> Thank you")
    assert not loses_quote(SENT, SENT)


def test_cutting_the_answer_down_to_the_draft_is_refused():
    original = "Memory has only part of it: " + "details " * 60 + "\nDraft:\n> Hello"
    assert loses_quote(original, "Draft:\n> Hello")


def test_text_without_quotes_is_free_to_be_shortened():
    assert not loses_quote("A long internal explanation of what happened.", "Done.")


def test_the_check_asks_whether_it_is_still_the_same_message():
    prompt = reply_review_check.prompt_review_check({"original": "o", "revised": "r"}, None)
    assert "DIFFERENT MESSAGE" in prompt and "other_message" in prompt
    assert reply_review_check.verify_review_check({}, {"invented": False, "what": "", "other_message": True}) is None
    assert reply_review_check.verify_review_check({}, {"invented": False, "what": "", "other_message": "yes"})
