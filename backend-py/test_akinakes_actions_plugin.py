"""The actions of the old akinakes agents as tools of a role (app/plugins/akinakes_actions_plugin.py), against a small
stand-in for agent_lib/actions. Run: python -m pytest test_akinakes_actions_plugin.py -q"""

import asyncio
import sys

import pytest

pytest.importorskip("claude_agent_sdk")
from app import akinakes_channel as ch  # noqa: E402
from app.plugins import akinakes_actions_plugin as ap  # noqa: E402

USERS = '''
class PermissionDenied(Exception):
    pass

def is_admin(caller_email: str) -> bool:
    return True

def list_users(caller_email: str) -> list[str]:
    """Return the users."""
    return ["alice", caller_email]

def assign_role(user_reference: str, profile: str, caller_email: str, scope_type: str = "global") -> dict:
    """Assign a profile."""
    if caller_email != "root":
        raise PermissionDenied("Only a superadmin assigns roles.")
    return {"user": user_reference, "profile": profile, "scope": scope_type}
'''


@pytest.fixture
def lib(tmp_path, monkeypatch):
    actions = tmp_path / "agent_lib" / "actions"
    actions.mkdir(parents=True)
    (tmp_path / "agent_lib" / "__init__.py").write_text("")
    (actions / "__init__.py").write_text("")
    (actions / "users.py").write_text(USERS)
    for name in [m for m in sys.modules if m == "agent_lib" or m.startswith("agent_lib.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setenv("AKINAKES_LIB_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "path", list(sys.path))
    return tmp_path


def asked_by(monkeypatch, who):
    msg = ch.make_message("chatSecretary", "chat.message", chain_id="C1", asked_by=who, room_id="r1", text="x")
    monkeypatch.setattr(ch, "_pending", {"C1": msg})
    monkeypatch.setattr(ch, "session_chain_id", lambda given: "C1")


def run(coro):
    return asyncio.run(coro)


def test_no_actions_unless_the_role_asks_for_them(monkeypatch):
    monkeypatch.delenv("AKINAKES_ACTIONS", raising=False)
    assert ap._plugin() is None
    monkeypatch.setenv("AKINAKES_ACTIONS", "nonsense")
    assert ap._plugin() is None


def test_actions_become_tools_without_the_callers_identity(lib, monkeypatch):
    monkeypatch.setenv("AKINAKES_ACTIONS", "users")
    tools = {t.name: t for t in ap._plugin().tools}
    assert set(tools) == {"users_list_users", "users_assign_role"}      # is_admin is a helper, not an action
    schema = tools["users_assign_role"].input_schema
    assert list(schema["properties"]) == ["user_reference", "profile", "scope_type"] and schema["required"] == ["user_reference", "profile"]
    assert tools["users_list_users"].description == "Return the users."


def test_the_function_runs_for_the_person_who_asked(lib, monkeypatch):
    monkeypatch.setenv("AKINAKES_ACTIONS", "users")
    tools = {t.name: t for t in ap._plugin().tools}
    asked_by(monkeypatch, "bob")
    assert '"bob"' in run(tools["users_list_users"].handler({"caller_email": "mallory"}, None))["text"]   # not the model's to choose
    denied = run(tools["users_assign_role"].handler({"user_reference": "carol", "profile": "employee"}, None))
    assert denied["is_error"] and "Only a superadmin" in denied["content"][0]["text"]
    asked_by(monkeypatch, "root")
    ok = run(tools["users_assign_role"].handler({"user_reference": "carol", "profile": "employee"}, None))
    assert '"scope": "global"' in ok["text"]


def test_nobody_asked_nobody_to_act_for(lib, monkeypatch):
    monkeypatch.setenv("AKINAKES_ACTIONS", "users")
    tools = {t.name: t for t in ap._plugin().tools}
    monkeypatch.setattr(ch, "_pending", {})
    monkeypatch.setattr(ch, "session_chain_id", lambda given: "none")
    assert run(tools["users_list_users"].handler({}, None))["is_error"]


def test_the_coder_runs_python_in_the_old_agents_sandbox(tmp_path, monkeypatch):
    (tmp_path / "sandbox.py").write_text("import subprocess, sys\ndef run_python(code, timeout=5):\n"
                                         "    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=timeout)\n"
                                         "    return {'stdout': p.stdout, 'stderr': p.stderr, 'exit_code': p.returncode, 'timed_out': False}\n")
    monkeypatch.setenv("AKINAKES_CODER_DIR", str(tmp_path))
    monkeypatch.setenv("AKINAKES_ACTIONS", "coder")
    (tool,) = ap._plugin().tools
    assert '"stdout": "42\\n"' in run(tool.handler({"code": "print(6*7)"}, None))["text"]
    assert run(tool.handler({"code": " "}, None))["is_error"]
