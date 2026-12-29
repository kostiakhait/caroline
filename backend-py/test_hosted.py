"""A Caroline hosted by RoCat: ports, origins, updater and folders come from the host's environment; today's defaults when unset.
Run: python -m pytest test_hosted.py -q"""
import importlib

import pytest

from app import origin_guard, update_service, workspace_dir


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for v in ("CAROLINE_ALLOWED_ORIGINS", "CAROLINE_SHELL_PORT", "CAROLINE_HOSTED", "CAROLINE_UPDATE_DISABLE", "CAROLINE_WORKSPACE_DIR",
              "CAROLINE_SLACK_OAUTH_PORT", "CAROLINE_SIGNAL_PORT_SELF", "CAROLINE_SIGNAL_PORT_OWNER"):
        monkeypatch.delenv(v, raising=False)


def test_defaults_are_todays():
    assert origin_guard.LINUX_SHELL_FRONTEND_ORIGIN == "http://127.0.0.1:48767"
    assert origin_guard.is_cross_origin_browser_request("chrome://caroline", 48765)
    assert origin_guard.is_cross_origin_browser_request("ferret://builder", 48765)
    assert not origin_guard.is_cross_origin_browser_request("https://caroline.local", 48765)
    assert not origin_guard.is_cross_origin_browser_request(None, 48765)


def test_host_gives_its_pages_exactly(monkeypatch):
    monkeypatch.setenv("CAROLINE_ALLOWED_ORIGINS", "chrome://caroline, ferret://builder/ ,*,https://*.evil.com,ferret://")
    assert origin_guard.host_allowed_origins() == {"chrome://caroline", "ferret://builder"}
    assert not origin_guard.is_cross_origin_browser_request("chrome://caroline", 1)
    assert not origin_guard.is_cross_origin_browser_request("ferret://builder", 1)
    assert origin_guard.is_cross_origin_browser_request("chrome://settings", 1)
    assert origin_guard.is_cross_origin_browser_request("ferret://other", 1)
    assert origin_guard.is_cross_origin_browser_request("https://evil.com", 1)


def test_ports_from_the_host(monkeypatch):
    monkeypatch.setenv("CAROLINE_SHELL_PORT", "50111")
    monkeypatch.setenv("CAROLINE_SLACK_OAUTH_PORT", "50112")
    monkeypatch.setenv("CAROLINE_SIGNAL_PORT_SELF", "50113")
    monkeypatch.setenv("CAROLINE_SIGNAL_PORT_OWNER", "50114")
    assert importlib.reload(origin_guard).LINUX_SHELL_FRONTEND_ORIGIN == "http://127.0.0.1:50111"
    from app import signal_channel, slack_channel
    assert importlib.reload(slack_channel).OAUTH_CALLBACK_PORT == 50112
    assert importlib.reload(signal_channel).DAEMON_PORT_BY_ACCOUNT == {"self": 50113, "owner": 50114}
    for var in ("CAROLINE_SHELL_PORT", "CAROLINE_SLACK_OAUTH_PORT", "CAROLINE_SIGNAL_PORT_SELF", "CAROLINE_SIGNAL_PORT_OWNER"):
        monkeypatch.delenv(var)
    importlib.reload(origin_guard); importlib.reload(slack_channel)
    assert importlib.reload(signal_channel).DAEMON_PORT_BY_ACCOUNT == {"self": 7592, "owner": 7593}
    assert slack_channel.OAUTH_CALLBACK_PORT == 17623


def test_updater_is_off_when_disabled(monkeypatch, tmp_path):
    svc = update_service.UpdateService(base_url="http://127.0.0.1:1", platform="windows", version="1.0.0", runtime=0, download_dir=tmp_path)

    def boom(*a, **k):
        raise AssertionError("the server was asked")
    monkeypatch.setattr(svc, "check", boom)
    monkeypatch.setenv("CAROLINE_UPDATE_DISABLE", "1")
    assert update_service.disabled()
    assert svc.run_once()["status"] == "idle"
    import asyncio
    asyncio.run(svc.run_forever())          # returns at once
    from app import update_cli
    assert "updates are off" in update_cli.apply(tmp_path)
    monkeypatch.delenv("CAROLINE_UPDATE_DISABLE")
    assert not update_service.disabled()


def test_hosted_needs_its_own_folders(monkeypatch, tmp_path):
    monkeypatch.setenv("CAROLINE_HOSTED", "1")
    with pytest.raises(RuntimeError):
        importlib.reload(workspace_dir)
    monkeypatch.setenv("CAROLINE_WORKSPACE_DIR", str(tmp_path / "ws"))
    mod = importlib.reload(workspace_dir)
    assert mod.WORKSPACE_DIR == str(tmp_path / "ws")
    assert mod.private_temp_dir() == str(tmp_path / "ws" / "tmp")
    monkeypatch.delenv("CAROLINE_HOSTED")
    importlib.reload(workspace_dir)


def test_hosted_does_not_read_the_standalone_settings(monkeypatch, tmp_path):
    from app.plugins import companion_api
    (tmp_path / "Caroline").mkdir()
    (tmp_path / "Caroline" / "settings.json").write_text('{"OpenTabIds": ["1"], "TabNames": {}}', encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert companion_api._desktop_settings_tab_list() == [{"id": "1", "name": "Tab 1"}]
    monkeypatch.setenv("CAROLINE_HOSTED", "1")
    assert companion_api._desktop_settings_tab_list() is None
