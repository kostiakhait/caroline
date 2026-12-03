"""The game constructor never takes a task up again by itself (owner, 2026-12-03); everywhere else she does."""
from app import durability, product_role
from app.chat_session_mixins.retry_reconnect import RetryReconnectMixin


def test_only_the_constructor_does_not_resume(monkeypatch):
    monkeypatch.delenv("CAROLINE_FERRET_EDITOR", raising=False)
    assert product_role.self_resume_applies()
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", "1")
    assert not product_role.self_resume_applies()


def test_forget_unfinished_work_drops_all_four(tmp_path):
    ws, tab = str(tmp_path), "ferret"
    durability.save_pending_turn(ws, tab, "put the saddle on the horse", [])
    durability.save_pending_operation(ws, tab, "op1", "gpu_blender", {})
    durability.save_pending_api_retry(ws, tab, "rate_limit", False)
    durability.save_pending_one_shot_followup(ws, tab, "cc_cli_limit_message", False)
    durability.forget_unfinished_work(ws, tab)
    assert not durability.peek_pending_turn(ws, tab)
    assert not durability.peek_pending_operations(ws, tab)
    assert not durability.peek_pending_api_retry(ws, tab)
    assert not durability.peek_pending_one_shot_followup(ws, tab)


def test_no_retry_timer_is_armed_in_the_constructor(monkeypatch, tmp_path):
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", "1")

    class Session:
        tab_id, workspace_dir, api_retry_timer, one_shot_followup_timer = "ferret", str(tmp_path), None, None

        def _stopped_by_user(self, *_a):
            return False

    s = Session()
    RetryReconnectMixin._schedule_api_retry(s, "rate_limit", False)
    RetryReconnectMixin._schedule_one_shot_followup_check(s, "cc_cli_limit_message", False)
    assert s.api_retry_timer is None and s.one_shot_followup_timer is None
    assert not durability.peek_pending_api_retry(str(tmp_path), "ferret")
