"""A finished background command or sub-agent reports into the tab's own main session (2026-12-28), never into a new
session of its own; mid-turn, the CLI hands a shell command's notification to that turn itself. A standing agent's own
session keeps its own route. Run: python -m pytest test_background_report_routing.py -q"""
import asyncio
from types import MethodType, SimpleNamespace

from claude_agent_sdk import TaskNotificationMessage

from app.chat_session_mixins import watchdog as wd


def _note(task_id="b1"):
    return TaskNotificationMessage(subtype="task_notification", data={}, task_id=task_id, status="completed",
                                   output_file="x", summary="done", uuid="u", session_id="s")


def _run(monkeypatch, task_type, turn_pending, tab_id="1", main=None, agent_activity=False):
    got = []
    monkeypatch.setattr(wd.agent_registry, "running", lambda ws, tab: {"b1": {"description": "cp a b", "task_type": task_type}})
    monkeypatch.setattr(wd.agent_registry, "finish", lambda *a, **k: None)

    class Pseudo:
        tab_id = "1-bg-b1"

        def inject_own_note(self, text, suppress_narration=False):   # a report of her own work (2026-12-29)
            got.append("new session")

    async def get_or_create(real_tab, activity, getter):
        return Pseudo()

    monkeypatch.setattr(wd.pseudo_tab, "get_or_create_pseudo_session", get_or_create)
    monkeypatch.setattr(wd.pseudo_tab, "set_pseudo_turn_task", lambda *a: None)
    monkeypatch.setattr(wd, "get_sessions_getter", lambda: (lambda tab: main if tab == "1" else None))
    import app.background_context as bc
    import app.akinakes_agents as sa
    monkeypatch.setattr(bc, "context_block", lambda *a: "")
    monkeypatch.setattr(sa, "is_agent_activity", lambda activity: agent_activity)
    stub = SimpleNamespace(workspace_dir="ws", tab_id=tab_id, turn_pending=turn_pending, ended=False,
                           inject_own_note=lambda *a, **k: got.append("self"))
    stub._background_result_home = MethodType(wd.WatchdogMixin._background_result_home, stub)
    asyncio.run(wd.WatchdogMixin._track_background_tasks(stub, _note()))
    return got


def _main(got_list):
    return SimpleNamespace(tab_id="1", ended=False, inject_own_note=lambda *a, **k: got_list.append("main"))


def test_shell_command_mid_turn_stays_with_the_live_turn(monkeypatch):
    assert _run(monkeypatch, "local_bash", turn_pending=True) == []


def test_shell_command_after_the_turn_goes_back_to_the_tab_session(monkeypatch):
    assert _run(monkeypatch, "local_bash", turn_pending=False) == ["self"]


def test_sub_agent_goes_back_to_the_tab_session(monkeypatch):
    assert _run(monkeypatch, "local_agent", turn_pending=True) == ["self"]


def test_a_background_sessions_command_goes_to_the_tabs_main_session(monkeypatch):
    seen = []
    assert _run(monkeypatch, "local_bash", turn_pending=False, tab_id="1-bg-r7", main=_main(seen)) == []
    assert seen == ["main"]


def test_closed_tab_keeps_the_old_route(monkeypatch):
    assert _run(monkeypatch, "local_bash", turn_pending=False, tab_id="1-bg-r7", main=None) == ["new session"]


def test_a_standing_agents_own_session_keeps_its_route(monkeypatch):
    seen = []
    assert _run(monkeypatch, "local_agent", turn_pending=False, tab_id="1-bg-ag1", main=_main(seen), agent_activity=True) == ["new session"]
    assert seen == []
