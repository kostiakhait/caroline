"""Caroline's own Claude Code home (app/claude_home.py): the CLI never runs in the Windows user's ~/.claude."""

from pathlib import Path

import pytest

from app import claude_home, durability


@pytest.fixture
def env(monkeypatch, tmp_path):
    home = tmp_path / "user-home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    # apply() writes os.environ itself: registered here so the test's end puts the old values back
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "unset-by-test")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "unset-by-test")
    monkeypatch.delenv("CAROLINE_CLAUDE_CONFIG_DIR", raising=False)
    workspace = tmp_path / "Caroline" / "workspace"
    workspace.mkdir(parents=True)
    return home, str(workspace)


def test_cli_gets_her_own_home_and_no_auto_memory(env):
    _home, workspace = env
    import os

    got = claude_home.apply(workspace)
    assert got == Path(workspace) / "claude-config"
    assert got.is_dir()
    assert os.environ["CLAUDE_CONFIG_DIR"] == str(got)
    assert os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"


def test_transcripts_move_from_the_user_home_once(env):
    home, workspace = env
    old = home / ".claude" / "projects" / claude_home.project_slug(workspace)
    (old / "memory").mkdir(parents=True)
    (old / "s1.jsonl").write_text("{}\n", encoding="utf-8")

    claude_home.apply(workspace)

    new = durability.claude_project_dir(workspace)
    assert new == Path(workspace) / "claude-config" / "projects" / claude_home.project_slug(workspace)
    assert (new / "s1.jsonl").read_text(encoding="utf-8") == "{}\n"
    assert not old.exists()

    # a later start finds her own folder already there and touches nothing in the user's home
    old.mkdir(parents=True)
    (old / "late.jsonl").write_text("x", encoding="utf-8")
    claude_home.apply(workspace)
    assert (old / "late.jsonl").exists()
    assert not (new / "late.jsonl").exists()


def test_host_names_the_folder(env, monkeypatch, tmp_path):
    _home, workspace = env
    monkeypatch.setenv("CAROLINE_CLAUDE_CONFIG_DIR", str(tmp_path / "host-given"))
    assert claude_home.apply(workspace) == tmp_path / "host-given"
    assert durability.claude_project_dir(workspace).parent == tmp_path / "host-given" / "projects"


def test_settings_file_switches_auto_memory_off():
    import json

    from app.chat_session_shared import _SETTINGS_FILE_CONTENT

    assert json.loads(_SETTINGS_FILE_CONTENT) == {"autoCompactEnabled": True, "autoMemoryEnabled": False}
