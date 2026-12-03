"""The sw verifier and a question a tool told the assistant to ask (small_model_engine._PERSON_ASKED, 2026-12-02): such a question goes to the
user; any other question while a stronger tier exists still does not."""
from app import small_model_engine as sme

REFUSE = "Never OK a reply that asks the user something"


def prompt(asked, can_escalate=True):
    tracker = sme._TurnTracker()
    tracker.person_asked = asked
    return sme._build_verification_prompt(tracker, "Start the companion, or use the paid cloud?", can_escalate, ['gpu_blender -> {"state": "needs-companion"}'])


def test_the_states_that_ask_the_person():
    for state in ("needs-companion", "needs-cloud", "needs-permission", "needs-install"):
        assert sme._PERSON_ASKED.search('{"state": "%s"}' % state)
    assert not sme._PERSON_ASKED.search('{"state": "done", "note": "no companion needed"}')


def test_an_ordinary_question_is_still_unfinished_work():
    assert REFUSE in prompt(False)


def test_a_question_the_tool_asked_for_goes_to_the_user():
    for can_escalate in (True, False):
        text = prompt(True, can_escalate)
        assert REFUSE not in text and "never remove the question from it" in text
