"""app/ferret_desk.py: the desktop actions of the Ferret builder's machine tools in RoCat (the protocol of the
companion's Desktop.cs: FERRET_DESK in, one JSON line out). Only actions that change nothing on the screen run here."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

import pytest

from app import ferret_desk

HERE = os.path.dirname(os.path.abspath(__file__))
win = pytest.mark.skipif(sys.platform != "win32", reason="the desktop actions are for Windows")


def _run(action: dict) -> tuple[int, dict]:
    env = {**os.environ, "FERRET_DESK": json.dumps(action)}
    p = subprocess.run([sys.executable, os.path.join(HERE, "app", "ferret_desk.py")], env=env, capture_output=True, text=True, timeout=60)
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


@win
def test_keys_as_desktop_cs_named_them():
    from app.plugins import _win32 as w
    assert ferret_desk._vk(w, "ctrl") == 0x11
    assert ferret_desk._vk(w, "Enter") == 0x0D
    assert ferret_desk._vk(w, "menu") == 0x5D
    assert ferret_desk._vk(w, "f12") == 0x7B
    assert ferret_desk._vk(w, "/") not in (0, 0xFF)  # any character of the layout, as VkKeyScan
    with pytest.raises(ferret_desk.DeskError):
        ferret_desk._vk(w, "nosuchkey")


@win
def test_unknown_action_and_missing_arguments_are_answers():
    code, res = _run({"action": "dance"})
    assert code == 1 and res == {"ok": False, "error": 'no desktop action "dance"'}
    code, res = _run({"action": "click", "x": 5})
    assert code == 1 and res["ok"] is False and "y is required" in res["error"]


@win
def test_windows_and_screenshot_answer_as_desktop_cs():
    code, res = _run({"action": "windows"})
    assert code == 0 and res["ok"] is True and isinstance(res["windows"], list)
    for x in res["windows"]:
        assert set(x) == {"title", "pid", "process", "x", "y", "width", "height", "minimized", "focused"}
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "s.png")
        code, res = _run({"action": "screenshot", "out": out, "maxWidth": 320})
        assert code == 0 and res["ok"] is True
        assert res["width"] <= 320 and os.path.getsize(out) > 0
        assert res["scale"] == pytest.approx(res["screenWidth"] / res["width"]) or res["scale"] == 1
        assert {"originX", "originY", "screenHeight", "cursor"} <= set(res)
