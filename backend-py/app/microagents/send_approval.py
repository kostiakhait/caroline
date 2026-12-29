"""Two judgements that stand between a question to the owner and a send (2026-12-02).

send.approval.shown -- a draft was shown and the owner answered: is the answer a go for THIS send, exactly as shown?
send.approval.asked -- the assistant asked something and nobody has answered: is this send what it asked about?

Incident 2026-12-02: a correction of the shown draft (another sender, a copy added) was taken for a yes, and the
old version went out; later the assistant asked whether to send again and sent without the answer.

2026-12-22: "Yes, send it with a copy to <address>" was judged "changes" although the call carried exactly that copy,
and the owner had to say yes a second time. A go with a change of the addressing in the same answer (a recipient or a
copy added or removed, another sending mailbox) is a yes when the call carries exactly that change; a change of the
text or the subject still has to be shown first.

Client-side only. Run on the careful ladder (CAREFUL): a wrong "yes" cannot be taken back."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

SHOWN = "send.approval.shown"
ASKED = "send.approval.asked"
CAREFUL = True

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_SHOWN_PROMPT = (
    "An AI assistant showed its user a draft of an outgoing message. What was said after it is below. The "
    "assistant is now about to run the send call below. May it?\n\n"
    "Decide by the user's LATEST word on this draft:\n"
    '- "yes": an unconditional go for sending it as shown: the same text and subject, and the same sender, recipients and copies unless he changed them in the same answer (see below).\n'
    '- "changes": the user asks to change the TEXT or the SUBJECT (wording, content, attachments, the sender\'s '
    "display name, time) -- even when it also says \"send\". A changed text is never a yes to the old version; the new "
    "one has to be shown first.\n"
    "A go given together with a change of the ADDRESSING in the same answer -- a recipient or a copy added or removed, "
    "another sending mailbox (\"yes, send it with a copy to X\", \"send, but from my other mailbox\") -- is \"yes\" "
    "when the call carries exactly that change and is otherwise as shown; write that change in `addressing`, never in "
    "`changes`. When the call does not carry it exactly (the copy missing or to another address, another change "
    "besides), it is \"changes\".\n"
    '- "no": refuses, stops, or postpones.\n'
    '- "unclear": anything else, including a remark or a question about something else.\n'
    "A go stays given: a later question or complaint about why it has not gone yet, or about something else, does "
    "not withdraw it.\n"
    "A short go such as \"ok, send\" to the draft is \"yes\". Names in the draft where the call has addresses, the "
    "assistant's own remarks around the draft, and markup are not differences.\n"
    "Only the USER lines give or refuse a go. The ASSISTANT lines only show what he was answering; her words are never "
    "a yes, and what she offered counts only once he chose it.\n"
    "Not a change (write it in `choice`, never in `changes`): with the text as shown, the user picks one of the options the assistant "
    "offered or asked about after the draft (which number, SIM or mailbox to send from, which address of the same "
    "person), or says which of his own phone numbers it goes from when the draft named none. An order to send with "
    "that choice (\"send from <number>\") is \"yes\" when the call has exactly the latest choice, and \"changes\" when it "
    "has another. An earlier wish the assistant said is impossible is replaced by his later choice.\n"
    'Also "changes" when the send call differs from what was shown together with what the user said: another '
    "sending mailbox or account, other recipients or copies than he asked for.\n"
    "In the call, `address`/`from` is the mailbox it goes from, `fromNumber` the phone number; `account` \"owner\" is the user's own account, "
    "\"self\" the assistant's.\n\n"
    "First write in `choice` the option the user picked, as defined above (\"\" when none), and in `addressing` the "
    "change of recipients, copies or sending mailbox he gave with his go (\"\" when none). Then write in `changes` "
    "what else the user asks to change, in a few words (\"\" when nothing is left besides the choice and the "
    "addressing): even one small addition makes the decision \"changes\", however the message begins.\n"
    'In `words` copy, character for character, the user\'s words that decide ("" when none do).\n\n'
    "SHOWN TO THE USER:\n<<<\n{shown}\n>>>\n\nWHAT WAS SAID AFTER IT (oldest first):\n<<<\n{exchange}\n>>>\n\n"
    "THE SEND CALL:\n<<<\n{call}\n>>>\n\n"
    'Reply with JSON: {{"choice": "", "addressing": "", "changes": "", "decision": "yes|changes|no|unclear", "words": "..."}}'
)

_ASKED_PROMPT = (
    "An AI assistant wrote the messages below to its user, and the user has NOT replied. The assistant is now about "
    "to make the send call below. Is there a question in these messages that is about THIS outgoing message: whether "
    "to send (or resend) it, from whom, to whom, with whom in copy, or with what text?\n\n"
    "First find such a question and copy it into `question`, character for character. It must be about the same "
    "message as the call: the same recipient and the same content. Another message to the same person is not it: a "
    "question about a request or a draft is not about a reply, a thanks or a confirmation sent to that person later, "
    "nor the other way round; when the question quotes or retells a text and the call's text says something else, it "
    "is not about this send. A question about another matter (what to do next, other data, another letter, another "
    "person) is not one either, however recent; then `question` is \"\" and `asked` is false.\n\n"
    "THE ASSISTANT'S UNANSWERED MESSAGES:\n<<<\n{messages}\n>>>\n\nTHE SEND CALL:\n<<<\n{call}\n>>>\n\n"
    'Reply with JSON: {{"question": "", "asked": false}}'
)


def prompt_shown(input: Any, context: Any) -> str:
    return _SHOWN_PROMPT.format(shown=input["shown"], exchange="\n---\n".join(input["exchange"]), call=input["call"])


def verify_shown(input: Any, output: Any) -> Optional[str]:
    if output.get("decision") not in ("yes", "changes", "no", "unclear"):
        return '"decision" must be yes, changes, no or unclear'
    if not isinstance(output.get("changes"), str):
        return '"changes" must be a string ("" when the user asks for none)'
    if output["decision"] == "yes":
        words = " ".join(str(output.get("words") or "").split()).casefold()
        said = " ".join(" ".join((input or {}).get("answers") or []).split()).casefold()
        if not words or words not in said:
            return 'a "yes" needs the user\'s own words, copied exactly into "words"'
    return None


def prompt_asked(input: Any, context: Any) -> str:
    return _ASKED_PROMPT.format(messages="\n---\n".join(input["messages"]), call=input["call"])


def verify_asked(input: Any, output: Any) -> Optional[str]:
    return None if isinstance(output.get("asked"), bool) else '"asked" must be a boolean'


def llm_agents() -> List["M.Agent"]:
    strings = {"type": "array", "items": _STRING}
    return [
        M.Agent(
            SHOWN, "1", "Whether the user's answer to a shown draft is a go for this very send.",
            input_schema=_object({"shown": _STRING, "answers": strings, "exchange": strings, "call": _STRING}),
            output_schema=_object({"choice": _STRING, "addressing": _STRING, "changes": _STRING, "decision": _STRING,
                                   "words": _STRING},
                                  required=["changes", "decision", "words"]),
            build_prompt=prompt_shown, verify=verify_shown,
        ),
        M.Agent(
            ASKED, "1", "Whether an unanswered question of the assistant is about this send.",
            input_schema=_object({"messages": strings, "call": _STRING}),
            output_schema=_object({"question": _STRING, "asked": {"type": "boolean"}}, required=["asked"]),
            build_prompt=prompt_asked, verify=verify_asked,
        ),
    ]
