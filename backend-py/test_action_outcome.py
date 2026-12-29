"""A call that changes something is made once; an answer that never came is checked, and a repeat goes through the
same check (2026-12-23, app/action_outcome.py; 22.12 a letter went out twice). Run:
python -m pytest test_action_outcome.py -q"""

import asyncio
import json

import httpx
import pytest

from app import action_outcome, operations
from app.plugins import sw_api
from app.plugins.loader import PluginTool


class Server:
    """The SquirrelWisdom API as the tests need it: email:send keeps the letter in Sent; `lose` says what goes wrong."""

    def __init__(self):
        self.sent = []
        self.attempts = 0
        self.lose = None   # "answer": the letter is kept, its answer lost; "line": nothing arrives

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("command") == "email:send":
            self.attempts += 1
            if self.lose == "line":
                self.lose = None
                raise httpx.ConnectError("connection refused", request=request)
            self.sent.append({"to": body["to"], "subject": body["subject"]})
            if self.lose == "answer":
                self.lose = None
                raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(200, json={".status": "ok", "messageId": f"<m{len(self.sent)}>"})
        if body.get("command") == "email:read":
            self.attempts += 1
            if self.attempts < 3:
                raise httpx.ConnectError("connection refused", request=request)
            return httpx.Response(200, json={".status": "ok", "text": "fine"})
        return httpx.Response(200, json={".status": "ok"})


@pytest.fixture
def server(monkeypatch):
    srv = Server()
    real = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs.pop("verify", None)
        return real(*args, transport=httpx.MockTransport(srv.handle), **kwargs)

    monkeypatch.setattr(sw_api.httpx, "AsyncClient", client)
    action_outcome._pending.clear()
    return srv


async def _post_letter(args, _rp):
    await sw_api.call_v2("email:send", to=args["to"], subject=args["subject"])
    return {"text": f'Sent to {args["to"]}.'}


async def _list_sent(_args, _rp):
    return {"text": json.dumps(_SERVER[0].sent)}


_SERVER = [None]
POST = PluginTool("post_letter", "Posts a letter to people.", {"to": str, "subject": str}, _post_letter)
LIST = PluginTool("list_sent", "Lists the letters in Sent.", {}, _list_sent)
LETTER = {"to": "a@example.org", "subject": "The book"}


@pytest.fixture
def mail(server, monkeypatch):
    _SERVER[0] = server
    changing = {"post_letter": True, "list_sent": False}
    monkeypatch.setattr(operations, "_tool_changes", lambda tool, tab_id: changing[tool.name])
    monkeypatch.setattr(action_outcome, "_changes", lambda tool, tab_id: changing[tool.name])
    monkeypatch.setattr(action_outcome, "_plugin_tools", lambda plugin, tab_id: [POST, LIST])
    asked = []

    def agent(name, payload):
        asked.append(name)
        if name == "sw.action.check":
            return {"tool": "list_sent", "args": {}, "why": "Sent shows a sent letter"}
        verdict = "done" if payload["found"].count("The book") else "not_done"
        if server_unclear[0]:
            verdict = "unclear"
        return {"verdict": verdict, "same_action": True, "why": f"{payload['found'].count('The book')} letter(s) in Sent"}

    server_unclear = [False]
    monkeypatch.setattr(action_outcome, "_run_agent", agent)
    return server, asked, server_unclear


def _call(args=LETTER):
    return asyncio.run(operations.dispatch("mail", POST.name, POST.handler, dict(args), wait_to_end=True, plugin_tool=POST))


def test_a_letter_whose_answer_was_lost_goes_once_and_is_reported_done(mail):
    server, asked, _ = mail
    server.lose = "answer"
    envelope = _call()
    assert server.attempts == 1 and len(server.sent) == 1          # not sent again by itself
    assert envelope["status"] == "done" and "DONE" in envelope["result"]["text"]
    assert asked == ["sw.action.check", "sw.action.verify"]


def test_a_letter_that_never_left_may_be_sent_again_and_the_repeat_goes(mail):
    server, _asked, _ = mail
    server.lose = "line"
    first = _call()
    assert first["status"] == "error" and "not done" in first["error"] and "may be made again" in first["error"]
    assert server.sent == [] and server.attempts == 1
    second = _call()
    assert second["status"] == "done" and len(server.sent) == 1


def test_an_unclear_letter_is_not_sent_again_once_the_check_finds_it(mail):
    server, asked, unclear = mail
    server.lose = "answer"
    unclear[0] = True
    first = _call()
    assert first["status"] == "error" and "not known" in first["error"]
    assert action_outcome.pending_for(None, "post_letter")
    unclear[0] = False
    asked.clear()
    again = _call()
    assert again["status"] == "done" and "ALREADY DONE" in again["result"]["text"]
    assert len(server.sent) == 1 and server.attempts == 1          # the repeat was not made
    assert asked == ["sw.action.check", "sw.action.verify"]
    assert not action_outcome.pending_for(None, "post_letter")


def test_a_still_unclear_letter_is_held(mail):
    server, _asked, unclear = mail
    server.lose = "answer"
    unclear[0] = True
    _call()
    again = _call()
    assert again["status"] == "error" and "still not known" in again["error"]
    assert server.attempts == 1


def test_a_read_is_still_repeated_on_a_broken_line(server):
    result = asyncio.run(sw_api.call_v2("email:read"))
    assert result["text"] == "fine" and server.attempts == 3


def test_a_changing_call_makes_one_attempt_on_a_broken_line(server):
    async def scenario():
        holder = {"unknown": None}
        token = action_outcome._CALL.set(holder)
        try:
            with pytest.raises(httpx.ConnectError):
                await sw_api.call_v2("email:read")
        finally:
            action_outcome._CALL.reset(token)
        return holder

    holder = asyncio.run(scenario())
    assert server.attempts == 1 and holder["unknown"] == "email:read: ConnectError"
