"""search.plan -- how a web search is run, decided by a microagent (owner's order 2026-12-29: "5 results does not do; the search
is to be steered by a microagent that decides by the importance of the task and the time for it").

Client-side only: run through the local microagent ladder by app/small_model_engine.py (_run_web_search_tool)."""

from __future__ import annotations

from typing import Any, List, Optional

from app.microagent_client import Microagent as M

SEARCH_PLAN = "search.plan"

_STRING = {"type": "string"}


def _object(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


_PROMPT = (
    "An assistant (Caroline) is about to search the web for a question while doing a task for her owner. You decide how the "
    "search is run: how many result pages it takes, how much of each page she reads, and how long she waits for it.\n\n"
    "Weigh two things. How important the task is: money, health, law, travel, a decision or a letter in the owner's name, a "
    "fact that will be acted on -- take more pages and longer excerpts, so that sources can be compared and a wrong page is "
    "outvoted; a passing question, a figure easy to check, small talk -- few pages, short excerpts. And how much time there is: "
    "a spoken conversation (voice) or a question the owner waits for at once wants a quick answer; background work, research "
    "or a report may take longer. Each result page costs money and time; take as many as the task really needs, not a round "
    "number.\n\n"
    "Question to search: {question}\nThe task it serves: {task}\nSpoken conversation: {voice}\n\n"
    'Reply with a JSON object: {{"results": <pages, at least 1>, "excerpt_chars": <characters read of each page, at least 200>, '
    '"timeout_s": <seconds to wait, at least 10>, "why": "<one line>"}}'
)


def prompt_search_plan(input: Any, context: Any) -> str:
    return _PROMPT.format(question=input.get("question") or "", task=input.get("task") or "(not given)",
                          voice="yes" if input.get("voice") else "no")


def verify_search_plan(input: Any, output: Any) -> Optional[str]:
    results, excerpt, timeout = output.get("results"), output.get("excerpt_chars"), output.get("timeout_s")
    if not isinstance(results, int) or isinstance(results, bool) or results < 1:
        return '"results" must be a whole number, at least 1'
    if not isinstance(excerpt, int) or isinstance(excerpt, bool) or excerpt < 200:
        return '"excerpt_chars" must be a whole number, at least 200'
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout < 10:
        return '"timeout_s" must be a number of seconds, at least 10'
    return None


def llm_agents() -> List["M.Agent"]:
    return [
        M.Agent(
            SEARCH_PLAN, "1",
            "Decides how many result pages a web search takes, how much of each is read and how long it may take, by the "
            "importance of the task and the time there is for it.",
            input_schema=_object({"question": _STRING, "task": _STRING, "voice": {"type": "boolean"}}, required=["question"]),
            output_schema=_object({"results": {"type": "integer"}, "excerpt_chars": {"type": "integer"},
                                   "timeout_s": {"type": "number"}, "why": _STRING}, required=["results", "excerpt_chars", "timeout_s"]),
            build_prompt=prompt_search_plan, verify=verify_search_plan,
        ),
    ]
