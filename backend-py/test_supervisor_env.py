"""supervisor._child_env: the runtime paths are defaults, a value the host put in the environment wins (RoCat wants its own ffmpeg).
supervisor.py needs fastapi at import, so the function is compiled alone from its source. Run: python -m pytest test_supervisor_env.py -q"""
import ast
import os
import types
from pathlib import Path

import pytest

ROOT = Path("/app/root")
HOST_VARS = ("CAROLINE_FFMPEG_PATH", "CAROLINE_CODEX_PATH", "CAROLINE_PYTHON_PATH", "CAROLINE_JAVA_HOME", "CAROLINE_SIGNAL_CLI_BAT",
             "PLAYWRIGHT_BROWSERS_PATH", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR")


def child_env(platform):
    src = (Path(__file__).parent / "supervisor.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_child_env")
    ns = {"os": os, "sys": types.SimpleNamespace(platform=platform), "_ROOT_DIR": ROOT, "BACKEND_PORT": 48765}
    exec(compile(ast.Module([node], []), "supervisor.py", "exec"), ns)
    return ns["_child_env"]()


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_host_values_win_and_defaults_stay(monkeypatch, platform):
    for v in HOST_VARS:
        monkeypatch.delenv(v, raising=False)
    default = child_env(platform)
    assert default["CAROLINE_FFMPEG_PATH"].startswith(str(ROOT / "runtime" / "ffmpeg"))       # unset: today's path
    assert default["CAROLINE_PYTHON_PATH"].startswith(str(ROOT / "runtime" / "python"))
    for v in HOST_VARS:
        monkeypatch.setenv(v, "HOST:" + v)
    hosted = child_env(platform)
    for v in HOST_VARS:
        if v in default or v in ("PLAYWRIGHT_BROWSERS_PATH",):
            assert hosted[v] == "HOST:" + v, (platform, v)
    assert hosted["CAROLINE_PORT"] == "48765"
