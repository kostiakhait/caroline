"""Hosted by RoCat, she is signed in with the account RoCat is signed in with (app/external_session.py, rocatd
/caroline/account). Run: python -m pytest test_rocat_account.py -q"""

import asyncio

import pytest

from app import external_session
from app.plugins import sw_api


@pytest.fixture
def hosted(monkeypatch, tmp_path):
    monkeypatch.delenv("CAROLINE_SW_USER", raising=False)
    monkeypatch.delenv("CAROLINE_SW_SESSION", raising=False)
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL", "127.0.0.1:1")
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL_TOKEN", "TOKEN")
    monkeypatch.setattr(external_session, "_LEFT_MARKER", tmp_path / "left")
    monkeypatch.setattr(sw_api, "CREDENTIALS_PATH", tmp_path / "credentials.json")
    external_session._load_from_env()
    monkeypatch.setattr(external_session, "_from_rocat", False)
    asked = []
    answers = {"code": 200, "session": "S1"}

    def fake_ask(control, token, fresh):
        asked.append((control, token, fresh))
        if answers["code"] != 200:
            return answers["code"], {}
        return 200, {"email": "Owner@Example.com", "session": answers["session"]}

    monkeypatch.setattr(external_session, "_ask_rocat", fake_ask)
    yield asked, answers
    monkeypatch.delenv("CAROLINE_ROCAT_CONTROL", raising=False)
    monkeypatch.delenv("CAROLINE_ROCAT_CONTROL_TOKEN", raising=False)
    external_session._load_from_env()
    external_session._from_rocat = False


def test_no_sign_in_of_her_own_takes_rocats_account(hosted):
    asked, _ = hosted
    assert asyncio.run(external_session.acquire_from_rocat())
    assert asked == [("127.0.0.1:1", "TOKEN", False)]
    assert sw_api.load_credentials() == {"email": "owner@example.com", "password": ""}
    assert asyncio.run(sw_api.mint_v2_session("owner@example.com", "")) == "S1"


def test_a_look_without_sign_in_asks_rocat_in_the_background(hosted):
    asked, _ = hosted

    async def look():
        assert sw_api.load_credentials() is None  # this look: not yet
        for _ in range(50):
            await asyncio.sleep(0.01)
            if external_session.active():
                break
        return sw_api.load_credentials()

    assert asyncio.run(look()) == {"email": "owner@example.com", "password": ""}
    assert asked and asked[0][2] is False


def test_her_own_sign_in_stays(hosted):
    asked, _ = hosted
    sw_api.CREDENTIALS_PATH.write_text('{"email": "me@x.com", "password": "pw"}', encoding="utf-8")
    assert not asyncio.run(external_session.acquire_from_rocat())
    assert asked == []
    assert sw_api.load_credentials() == {"email": "me@x.com", "password": "pw"}


def test_signed_out_here_is_not_signed_in_again(hosted):
    asked, _ = hosted
    external_session._LEFT_MARKER.write_text("signed out", encoding="utf-8")
    assert not asyncio.run(external_session.acquire_from_rocat())
    assert asked == []


def test_rocat_not_signed_in(hosted):
    _, answers = hosted
    answers["code"] = 401
    assert not asyncio.run(external_session.acquire_from_rocat())
    assert not external_session.active()


def test_a_refused_session_is_replaced_by_rocat(hosted, monkeypatch):
    asked, answers = hosted
    assert asyncio.run(external_session.acquire_from_rocat())
    answers["session"] = "S2"

    async def refused(body, **_kw):
        return {".status": "error", ".reason": "Missing or invalid session"}

    monkeypatch.setattr(sw_api, "_post_json", refused)
    assert asyncio.run(external_session.refresh_once())
    assert asked[-1][2] is True
    assert external_session.session() == "S2"
    assert not external_session._LEFT_MARKER.exists()
