"""A reply that only says the result cannot be confirmed is not a finished task when the work was not done (a recurring reminder's report,
2026-12-19: the mail report said "I cannot confirm that new letters were checked", no mail tool was called, the verifier let it out)."""
from app import small_model_engine as sme


def prompt(can_escalate=True):
    tracker = sme._TurnTracker()
    return sme._build_verification_prompt(
        tracker, "I cannot confirm that new letters were checked.", can_escalate, ['request_info -> {"ok": true}', 'save_info -> {"ok": true}'],
        claude_attempt=True,
    )


def test_a_statement_that_the_result_is_unknown_is_unfinished_work():
    text = prompt()
    assert "AN EXCUSE INSTEAD OF THE ACTION IS FORBIDDEN" in text
    assert "The task is the work, not a statement that its result is unknown" in text


def test_a_failure_shown_by_the_facts_still_counts_as_finished():
    assert "a service down, a usage cap) makes such a reply finished" in prompt()
