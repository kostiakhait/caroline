"""After the owner's Stop only his next message, sent after the click, starts work again (2026-12-28).
Run: python -m pytest test_owner_stop_latch.py -q"""
import asyncio
from types import MethodType, SimpleNamespace

from app.chat_session_mixins import stop_control as sc
from app.chat_session_mixins import turn_submission as ts


def _session():
    s = SimpleNamespace(tab_id="5", _held_user_messages=[], _held_user_flush=None)
    s._OUTSIDE_EVENT_PREFIXES = sc.StopControlMixin._OUTSIDE_EVENT_PREFIXES
    s._latch_owner_stop = MethodType(sc.StopControlMixin._latch_owner_stop, s)
    s._may_start_after_owner_stop = MethodType(sc.StopControlMixin._may_start_after_owner_stop, s)
    return s


class _Timer:
    cancelled = False

    def cancel(self):
        self.cancelled = True


def test_messages_held_for_merging_go_with_the_stop():
    s = _session()
    timer = _Timer()
    s._held_user_messages, s._held_user_flush = [("Но уже что-то выпускаешь", [], False)], timer
    s._latch_owner_stop()
    assert s._held_user_messages == [] and s._held_user_flush is None and timer.cancelled


def test_no_own_turn_until_the_owners_next_message():
    s = _session()
    s._latch_owner_stop()
    assert not s._may_start_after_owner_stop("[The app restarted while these agents ...]", False)
    assert not s._may_start_after_owner_stop("[Internal: an automatic check found ...]", False)
    assert s._may_start_after_owner_stop("[New IMPORTANT letter in ...]", False)        # news from outside
    assert s._may_start_after_owner_stop("[Calendar reminder (work): ...]", False)
    assert s._may_start_after_owner_stop("Покажи интерфейс", True)                      # his message after the click
    assert s._may_start_after_owner_stop("[Internal: ...]", False)                       # the latch is over


def test_without_a_stop_everything_starts():
    assert _session()._may_start_after_owner_stop("[Internal: ...]", False)


def test_a_message_in_the_balance_check_at_the_click_is_dropped(monkeypatch):
    import app.topup_gate as tg

    async def has_funds():
        s._latch_owner_stop()          # the click lands while the balance is being read
        return True

    monkeypatch.setattr(tg, "has_funds", has_funds)
    s = _session()
    s._owner_stop_epoch, s._topup_lock, s._topup_waiting, s._topup_pass = 0, None, 0, False
    submitted = []
    s.submit = lambda **kw: submitted.append(kw)

    async def publish_status():
        return None

    s._publish_status = publish_status
    asyncio.run(ts.TurnSubmissionMixin._topup_then_submit(s, {"is_real_user": True, "text": "x"}, 0))
    assert submitted == []
