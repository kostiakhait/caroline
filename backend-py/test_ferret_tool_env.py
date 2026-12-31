"""The Ferret command line's Blender and Python jobs (ferret aircraft) in the builder's Caroline: her interpreter and the found Blender."""
import os
import sys
from pathlib import Path

from app import dev_tools


def test_python_and_blender_are_given_and_what_is_set_stays(monkeypatch, tmp_path):
    monkeypatch.delenv("FERRET_PYTHON", raising=False)
    monkeypatch.delenv("FERRET_BLENDER", raising=False)
    blender = tmp_path / "blender.exe"
    blender.write_text("")
    monkeypatch.setenv("CAROLINE_BLENDER", str(blender))
    done = dev_tools.export_ferret_tool_env()
    assert os.environ["FERRET_BLENDER"] == str(blender) and done["FERRET_BLENDER"] == str(blender)
    assert Path(os.environ["FERRET_PYTHON"]).name.lower() != "pythonw.exe" and Path(os.environ["FERRET_PYTHON"]).parent == Path(sys.executable).parent
    monkeypatch.setenv("FERRET_PYTHON", "given")
    monkeypatch.setenv("FERRET_BLENDER", "given too")
    assert dev_tools.export_ferret_tool_env() == {} and os.environ["FERRET_PYTHON"] == "given"


def test_no_blender_found_sets_none(monkeypatch):
    monkeypatch.delenv("FERRET_BLENDER", raising=False)
    monkeypatch.setattr(dev_tools, "find_blender", lambda: None)
    dev_tools.export_ferret_tool_env()
    assert "FERRET_BLENDER" not in os.environ
