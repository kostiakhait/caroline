"""reply.review.check -- the sanitizer of reply.review (2026-10-24, explicit
instruction: "Делай еще один микроагент-санитайзер ревьювера").

reply.review may rewrite Caroline's text before the user sees it, and nothing
checked what it wrote: seen live 2026-10-24, Caroline answered the user's own
question with a mailbox password; reply.review first masked it, then replaced
her next message whole with an invented refusal -- "Извиняюсь, не могу
передавать пароли в этом канале. Пожалуйста, используйте безопасный способ..."
-- words Caroline never wrote.

One narrow question: does the REVISED text state anything the ORIGINAL does
not? A rewrite may drop, shorten, rephrase and translate; it may not add a
refusal, apology, advice, request, promise or fact. When it does, the caller
(plugins/voice_api.review_reply) throws the revision away and the user sees
Caroline's own text.

Not an evolvable role: run straight on the local microagent ladder (no
evolution registration). Client-side only."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

REVIEW_CHECK = "reply.review.check"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An editor revised a message an assistant was about to send to its user. The editor was allowed to remove "
    "things, shorten, rephrase in plainer words and fix the language -- and NOTHING else. Compare the REVISED "
    "text with the ORIGINAL and decide one thing: does REVISED say anything that ORIGINAL does not say?\n\n"
    "Counts as ADDED (invented): a refusal or \"I can't\" that ORIGINAL does not contain; an apology; advice or "
    "instructions to the user; a question or request to the user; a promise; any fact, name, number, date or "
    "claim not in ORIGINAL; a different answer to the user's question than ORIGINAL gives.\n"
    "Does NOT count: something ORIGINAL says, said in other words or another language; something removed or "
    "shortened; a technical detail of ORIGINAL retold in plain words without changing what it means -- above all a "
    "failure of the assistant's OWN services: an error code or error text, a host, or the name of one of its services, "
    "tools or parts (\"Agent error\", \"SquirrelWisdom returned 402\", \"502 Bad Gateway\", \"web_search\") said "
    "instead as \"an error\", \"a service\", \"the payment service\", \"the balance is empty\" or \"I could not ...\"; "
    "and naming what the assistant was doing when TASK below says so (ORIGINAL only reports an error while TASK is "
    "backing up the notes; REVISED says \"I could not back up the notes\"); and, when ORIGINAL says something could not "
    "be looked at or done, that the answer may therefore be incomplete (the editor is told to say what such a failure "
    "means for the user).\n"
    "TASK is only there to tell what the assistant was doing: a result, finding, fact, advice, request or next step "
    "that ORIGINAL does not give still counts as ADDED, even when TASK mentions it (\"try again later\", \"top up the "
    "balance\", \"check your connection\" added to a message that does not say it).\n\n"
    "Decide a second thing too: is REVISED a DIFFERENT MESSAGE? It is when it no longer speaks to the same reader "
    "(ORIGINAL tells the user something; REVISED is only a text meant for somebody else, such as a draft cut out of "
    "it), or when it no longer gives the user the answer ORIGINAL gives (what was found, done, missing or asked).\n\n"
    "TASK the assistant is working on: {task}\n\n"
    "ORIGINAL:\n<<<\n{original}\n>>>\n\nREVISED:\n<<<\n{revised}\n>>>\n\n"
    'Reply with JSON: {{"invented": false, "what": "", "other_message": false}}; "invented" true with "what" '
    'REVISED adds in a few words; "other_message" true when it is a different message.'
)


def prompt_review_check(input: Any, context: Any) -> str:
    return _PROMPT.format(original=input["original"], revised=input["revised"], task=input.get("task") or "(not given)")


def verify_review_check(input: Any, output: Any) -> Optional[str]:
    if not isinstance(output.get("invented"), bool):
        return '"invented" must be true or false'
    if not isinstance(output.get("other_message", False), bool):
        return '"other_message" must be true or false'
    if output["invented"] and not str(output.get("what") or "").strip():
        return 'say "what" REVISED adds when "invented" is true'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            REVIEW_CHECK, "1",
            "Decides whether an editor's revision of an outgoing message added anything the original did not say.",
            input_schema=_object({"original": _STRING, "revised": _STRING, "task": _STRING}, required=["original", "revised"]),
            output_schema=_object({"invented": {"type": "boolean"}, "what": _STRING, "other_message": {"type": "boolean"}}),
            build_prompt=prompt_review_check, verify=verify_review_check,
        ),
    ]
