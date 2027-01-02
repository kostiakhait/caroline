"""A turn broken by a lost Claude login, and the messages after it, wait and go on by themselves once the login works
again (PLAN-AKINAKES-AGENTS section 1a, 2026-12-28). Run: python -m pytest test_login_resume.py -q"""

import asyncio

import pytest

from app import subscription_mode, topup_gate
from app.chat_session import ChatSession


@pytest.fixture
def session(tmp_path, monkeypatch):
    sent = []

    async def send(envelope):
        sent.append(envelope)

    monkeypatch.setattr(topup_gate, "known_positive", lambda: True)
    monkeypatch.setattr(subscription_mode, "invalidate_claude_auth_status", lambda: None)
    s = ChatSession(tab_id="2", workspace_dir=str(tmp_path), send=send)
    s.sent = sent
    s.engine_kind = "claude"
    s.conn_state = {"kind": "not_logged_in", "reason": "Sign in"}
    return s


def logged_in(monkeypatch, source):
    class Mode:
        chat_source = source
        sw_logged_in = False

    async def resolve(_ws, _tab):
        return Mode()

    monkeypatch.setattr(subscription_mode, "resolve_mode", resolve)


def test_the_broken_turn_is_kept_once(session):
    session.pending_user_text, session.pending_attachments, session.pending_is_real_user, session.turn_is_voice = "do X", [], True, False
    session._hold_broken_turn_for_login()
    session._hold_broken_turn_for_login()
    assert [h["text"] for h in session.login_blocked_queued_turns] == ["do X"]
    assert session.login_blocked_queued_turns[0]["is_real_user"] is True


def test_a_message_while_signed_out_waits_and_the_tab_says_how_many(session, monkeypatch):
    logged_in(monkeypatch, "none")

    async def go():
        session.submit("continue", [], True, False)
        await asyncio.sleep(0)

    asyncio.run(go())
    assert [h["text"] for h in session.login_blocked_queued_turns] == ["continue"]
    assert not session.queue                              # nothing went to the engine
    state, reason = session._compute_public_status()
    assert state == "error" and "1 message waiting" in reason


def test_signed_in_again_the_held_turns_go_on_in_order(session, monkeypatch):
    logged_in(monkeypatch, "own-anthropic-oauth")
    session.login_blocked_queued_turns = [
        {"text": "first", "attachments": [], "is_real_user": True, "is_voice": False, "pending_text": None},
        {"text": "second", "attachments": [], "is_real_user": True, "is_voice": True, "pending_text": None},
    ]
    resubmitted = []
    session.submit = lambda text, attachments, is_real_user, is_voice, **_kept: resubmitted.append((text, is_voice))
    assert asyncio.run(session._check_login_restored(force=True)) is True
    assert resubmitted == [("first", False), ("second", True)]
    assert session.login_blocked_queued_turns == []
    assert session.conn_state["kind"] == "restarting"


def test_still_signed_out_nothing_moves_and_it_is_not_read_again_at_once(session, monkeypatch):
    logged_in(monkeypatch, "none")
    session.login_blocked_queued_turns = [{"text": "x", "attachments": [], "is_real_user": True, "is_voice": False}]
    assert asyncio.run(session._check_login_restored(force=True)) is False
    assert len(session.login_blocked_queued_turns) == 1
    logged_in(monkeypatch, "own-anthropic-oauth")
    assert asyncio.run(session._check_login_restored()) is False   # within LOGIN_PROBE_EVERY_S of the last read


def test_signed_in_with_nothing_held_the_tab_is_simply_connected(session, monkeypatch):
    logged_in(monkeypatch, "own-anthropic-key")
    assert asyncio.run(session._check_login_restored(force=True)) is True
    assert session.conn_state["kind"] == "connected"


def test_another_engine_is_never_held(session):
    session.engine_kind = "openai"
    assert session._login_blocked() is False


# An SW tab on Codex without its model key (2027-01-01, the owner's phone: Codex went to OpenAI's own API with no credential
# and answered "401 Unauthorized" every minute): it waits signed out like a Claude tab, and goes on once the key comes.
def sw_key(monkeypatch, key):
    from app import model_key_provisioning

    async def get():
        return key

    monkeypatch.setattr(model_key_provisioning, "get_model_provider_key", get)


def test_an_sw_tab_without_its_key_holds_the_messages(session, monkeypatch):
    session.engine_kind, session.engine_sw = "openai", True
    sw_key(monkeypatch, None)
    assert session._login_blocked() is True

    async def go():
        session.submit("hello", [], True, False)
        await asyncio.sleep(0)

    asyncio.run(go())
    assert [h["text"] for h in session.login_blocked_queued_turns] == ["hello"]
    assert not session.queue


def test_an_sw_tab_goes_on_once_its_key_comes(session, monkeypatch):
    session.engine_kind, session.engine_sw = "openai", True
    session.login_blocked_queued_turns = [{"text": "hello", "attachments": [], "is_real_user": True, "is_voice": False}]
    resubmitted = []
    session.submit = lambda text, attachments, is_real_user, is_voice, **_kept: resubmitted.append(text)
    sw_key(monkeypatch, None)
    assert asyncio.run(session._check_login_restored(force=True)) is False
    assert resubmitted == []
    sw_key(monkeypatch, "key.session")
    assert asyncio.run(session._check_login_restored(force=True)) is True
    assert resubmitted == ["hello"] and session.conn_state["kind"] == "restarting"


def test_an_expired_sign_in_is_told_from_a_token_about_to_be_refreshed(session, monkeypatch):
    """2027-01-02, live: the CLI emptied her sign-in, and every tab asked again every 90 s for hours."""
    refusal = "Failed to authenticate: OAuth session expired and could not be refreshed"
    monkeypatch.setattr(subscription_mode, "_stored_subscription_login", lambda _ws: False)
    assert session._login_expired(refusal) is True
    assert session._login_expired("invalid x-api-key") is False          # a refused key: another matter
    monkeypatch.setattr(subscription_mode, "_stored_subscription_login", lambda _ws: True)
    assert session._login_expired(refusal) is False


@pytest.mark.parametrize("wait", ["server", "compaction", "login"])
def test_a_note_that_waited_is_still_not_for_the_narrator(session, monkeypatch, wait):
    """2027-01-02, live: the note of her own start waited for the server and the narrator spoke it to the owner."""
    from app import sw_reach

    monkeypatch.setattr(sw_reach, "unreachable_reason", lambda: "502" if wait == "server" else None)
    session.conn_state = {"kind": "not_logged_in" if wait == "login" else "connected"}
    session.forced_compaction_result_pending = wait == "compaction"
    logged_in(monkeypatch, "none")

    async def go():
        session.submit("[a note of her start]", [], False, False, suppress_narration=True, own_note=True)
        await asyncio.sleep(0)
        assert not session.queue
        monkeypatch.setattr(sw_reach, "unreachable_reason", lambda: None)
        session.forced_compaction_result_pending = False
        if wait == "login":
            await session._resume_after_login("own-anthropic-oauth")
        elif wait == "server":
            session._drain_funds_blocked_queue()
        else:
            session._drain_compaction_queue()
        await asyncio.sleep(0)

    asyncio.run(go())
    assert session.turn_pending and session.current_turn_suppress_narration is True


def test_the_broken_turn_goes_on_once_and_only_after_the_old_process_is_closed(session, monkeypatch):
    """It was pending and held at once: the end of the old process replayed it, and the queue brought it a second time."""
    logged_in(monkeypatch, "own-anthropic-oauth")
    order = []

    class Old:
        async def disconnect(self):
            order.append(("closed", session.turn_pending, session.pending_user_text))

    async def go():
        session.client = Old()
        session.turn_pending = True
        session.pending_user_text, session.pending_is_real_user = "pay the bill", True
        session._hold_broken_turn_for_login()
        session.submit = lambda text, *a, **k: order.append(text)
        assert await session._check_login_restored(force=True) is True

    asyncio.run(go())
    assert order == [("closed", False, None), "pay the bill"]
