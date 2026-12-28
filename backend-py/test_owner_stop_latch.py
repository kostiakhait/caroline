"""After the owner's Stop only his next message, sent after the click, starts work again; nothing that came meanwhile is
lost -- it goes to the model with that message (2026-12-28). Run: python -m pytest test_owner_stop_latch.py -q"""
import asyncio
from types import MethodType, SimpleNamespace

from app.chat_session_mixins import stop_control as sc
from app.chat_session_mixins import turn_submission as ts


def _session():
    s = SimpleNamespace(tab_id="5", _held_user_messages=[], _held_user_flush=None, headless=True)   # headless: nothing on disk
    for name in ("_latch_owner_stop", "_keep_until_owner_speaks", "_join_kept_after_stop", "_save_after_stop"):
        setattr(s, name, MethodType(getattr(sc.StopControlMixin, name), s))
    return s


class _Timer:
    cancelled = False

    def cancel(self):
        self.cancelled = True


def test_messages_held_for_merging_wait_for_the_next_message():
    s = _session()
    timer = _Timer()
    s._held_user_messages, s._held_user_flush = [("Но уже что-то выпускаешь", [], False)], timer
    s._latch_owner_stop()
    assert timer.cancelled and s._held_user_flush is None
    assert s._held_user_messages == [] and s._after_stop_kept == [("Но уже что-то выпускаешь", [])]   # kept for the next message


def test_what_comes_meanwhile_goes_with_the_owners_next_message():
    s = _session()
    s._latch_owner_stop()
    s._keep_until_owner_speaks("[The app restarted while these agents ...]")
    s._keep_until_owner_speaks("[New IMPORTANT letter in ...]", [{"name": "a.pdf"}])
    text, attachments = s._join_kept_after_stop("Покажи интерфейс", [])
    assert text == "[The app restarted while these agents ...]\n\n[New IMPORTANT letter in ...]\n\nПокажи интерфейс"
    assert attachments == [{"name": "a.pdf"}]
    assert not s._owner_stop_latched and s._after_stop_kept == []


def _submit_session():
    s = _session()
    s._owner_stop_latched = False
    s._topup_pass = False
    return s


def test_submit_keeps_own_turns_and_joins_them_to_the_owners_message(monkeypatch):
    s = _submit_session()
    s._latch_owner_stop()
    seen = []

    class Stop(Exception):
        pass

    def after_gate(*a, **k):   # the first thing submit() does past the Stop gate
        seen.append("past the gate")
        raise Stop

    import app.topup_gate as tg
    monkeypatch.setattr(tg, "known_positive", after_gate)
    ts.TurnSubmissionMixin.submit(s, "[Internal: an automatic check found ...]", [], False)
    assert seen == [] and len(s._after_stop_kept) == 1
    try:
        ts.TurnSubmissionMixin.submit(s, "Покажи интерфейс", [], True)
    except Stop:
        pass
    assert seen == ["past the gate"] and s._after_stop_kept == [] and not s._owner_stop_latched


def test_a_message_in_the_balance_check_at_the_click_is_kept(monkeypatch):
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
    asyncio.run(ts.TurnSubmissionMixin._topup_then_submit(s, {"is_real_user": True, "text": "Но уже что-то выпускаешь"}, 0))
    assert submitted == [] and s._after_stop_kept == [("Но уже что-то выпускаешь", [])]


def _disk_session(ws):
    s = _session()
    s.workspace_dir, s.headless = str(ws), False
    s._restore_after_stop = MethodType(sc.StopControlMixin._restore_after_stop, s)
    return s


def test_the_stop_and_what_it_keeps_outlive_a_restart(tmp_path):
    s = _disk_session(tmp_path)
    s._held_user_messages = [("Но уже что-то выпускаешь", [], False)]
    s._latch_owner_stop()
    s._keep_until_owner_speaks("[New IMPORTANT letter in ...]", [{"name": "a.pdf"}])
    again = _disk_session(tmp_path)           # the backend went down and came back
    again._restore_after_stop()
    assert again._owner_stop_latched
    assert again._after_stop_kept == [("Но уже что-то выпускаешь", []), ("[New IMPORTANT letter in ...]", [{"name": "a.pdf"}])]
    text, _ = again._join_kept_after_stop("Покажи интерфейс", [])
    assert text.endswith("Покажи интерфейс") and text.startswith("Но уже что-то выпускаешь")
    assert not list(tmp_path.glob("after-stop-*.json"))   # his message took it all: nothing left on disk
