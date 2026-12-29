"""One desktop action of the Ferret builder's machine tools inside RoCat (PLAN-ROCAT-BUILDER 4.4.4, 2026-12-12).

The Ferret tools of RoCat (ferret/tools/ue-bridge/agent/machine.mjs, a Node service under rocatd) run this with
Caroline's bundled Python, once per action, only after the person allowed the machine in her chat -- the same
protocol as the companion's `FerretUEBridge.exe --desk` (ferret/tools/ue-bridge/app/Desktop.cs), which it replaces
there, so the page's tools and their answers do not change:

  input   the action as JSON in the environment variable FERRET_DESK
  output  one JSON line on stdout ({"ok": true, ...} or {"ok": false, "error": ...}); exit code 0 when it worked

  screenshot {out, window?, maxWidth?}   click {x, y, button?, double?}   move {x, y}   drag {x, y, toX, toY}
  scroll {x?, y?, amount}   type {text}   key {keys: "ctrl+s" | "enter" ...}   windows {}   focus {title? | pid?}
  open {target}

On macOS the same actions run on her Quartz code (run_mac; coordinates are points).
The Win32 work is Caroline's own (app.plugins._win32: cursor, buttons, wheel, SendInput, window enumeration,
GDI capture, Pillow downscale): one implementation of the desktop for her and for the builder. Coordinates are the
screen's physical pixels: the process is made per-monitor DPI aware, as Desktop.cs was, and only the helpers that
do not switch the thread to system awareness are called.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from ctypes import wintypes
from typing import Any

if __package__ in (None, ""):  # run as a file: backend-py on the path
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class DeskError(Exception):
    pass


def _i(a: dict[str, Any], k: str) -> int:
    if a.get(k) is None:
        raise DeskError(f"{k} is required")
    return int(round(float(a[k])))


def _vk(w: Any, key: str) -> int:
    k = key.strip().lower()
    extra = {"menu": 0x5D, "apps": 0x5D}  # Desktop.cs: "menu" is the context-menu key
    if k in extra:
        return extra[k]
    try:
        return w.resolve_vk(k)
    except ValueError:
        pass
    if len(k) == 1:  # any other character on this keyboard layout, as VkKeyScan did
        scan = ctypes.windll.user32.VkKeyScanW(ord(k))
        if scan != -1 and (scan & 0xFF) != 0xFF:
            return scan & 0xFF
    raise DeskError(f'unknown key "{key}"')


def _windows(w: Any) -> list[dict[str, Any]]:
    out = []
    for h in w._enum(None):
        if not w.user32.IsWindowVisible(h):
            continue
        title = w._window_text(h)
        if not title:
            continue
        rect = w.RECT()
        w.user32.GetWindowRect(h, ctypes.byref(rect))
        out.append({"hwnd": h, "title": title, "pid": w.window_pid(h), "x": rect.left, "y": rect.top,
                    "width": rect.right - rect.left, "height": rect.bottom - rect.top,
                    "minimized": bool(ctypes.windll.user32.IsIconic(h))})
    return out


def _find(w: Any, a: dict[str, Any]) -> dict[str, Any]:
    pid = a.get("pid")
    title = a.get("title") if a.get("title") is not None else a.get("window")
    all_ = _windows(w)
    if pid is not None:
        hit = next((x for x in all_ if x["pid"] == int(pid)), None)
        if hit is None:
            raise DeskError(f"no visible window of process {pid}")
        return hit
    hit = next((x for x in all_ if title is not None and str(title).lower() in x["title"].lower()), None)
    if hit is None:
        raise DeskError(f'no visible window with "{title}" in its title')
    return hit


def _key(w: Any, vk: int, up: bool) -> None:
    w._send([w._key_input(vk=vk, flags=w.KEYEVENTF_KEYUP if up else 0)])


def _mac_key_parts(keys: str) -> tuple[list[str], str]:
    parts = [k.strip() for k in str(keys or "").split("+") if k.strip()]
    if not parts:
        raise DeskError("keys is required")
    return parts[:-1], parts[-1]


def run_mac(a: dict[str, Any]) -> dict[str, Any]:
    """The same actions on macOS, on Caroline's own Quartz code (app.plugins._mac_input / _mac_window / _mac_capture, which her
    desktop plugins use): coordinates are points of the screen (a Retina screen's pixels are halved), as in her own tools. Needs the
    Screen Recording and Accessibility permissions of the program that runs this (the Python of her runtime)."""
    from app.plugins._desktop import capture, input_, window

    act = a.get("action")
    buttons = {"right": "right", "middle": "middle"}

    def find() -> dict[str, Any]:
        pid, title = a.get("pid"), a.get("title") if a.get("title") is not None else a.get("window")
        found = window.list_windows(pid_filter=int(pid)) if pid is not None else [
            x for x in window.list_windows() if title is not None and str(title).lower() in (x["title"] + " " + x["className"]).lower()]
        if not found:
            raise DeskError(f"no visible window of process {pid}" if pid is not None else f'no visible window with "{title}" in its title')
        return found[0]

    if act == "screenshot":
        from app.plugins._image_util import crop_and_downscale
        if a.get("window") is not None:
            win = find()
            x, y, width, height = win["x"], win["y"], win["width"], win["height"]
            if width <= 0 or height <= 0:
                raise DeskError("the window has no size (it may be minimized)")
            full = capture.capture_window(win["hwnd"])
        else:  # every display together
            v = capture.virtual_screen()
            x, y, width, height = v["left"], v["top"], v["width"], v["height"]
            full = capture.grab_screen()
        max_width = int(a.get("maxWidth") or 1600)
        pic = crop_and_downscale(full, None, max_width)
        scale = width / pic.width if pic.width != width else 1
        out = a.get("out")
        if not out:
            raise DeskError("out is required")
        pic.save(out, format="PNG")
        cur = input_.get_mouse_position()
        return {"width": pic.width, "height": pic.height, "originX": x, "originY": y, "scale": scale,
                "screenWidth": width, "screenHeight": height, "cursor": [cur["x"], cur["y"]]}
    if act == "move":
        input_.move_mouse(_i(a, "x"), _i(a, "y"))
        return {}
    if act == "click":
        x, y, button = _i(a, "x"), _i(a, "y"), buttons.get(str(a.get("button") or "").lower(), "left")
        input_.click_mouse(x, y, button)
        if a.get("double") is True:
            time.sleep(0.06)
            input_.click_mouse(x, y, button)
        return {}
    if act == "drag":
        x0, y0, x1, y1 = _i(a, "x"), _i(a, "y"), _i(a, "toX"), _i(a, "toY")
        button = buttons.get(str(a.get("button") or "").lower(), "left")
        input_.move_mouse(x0, y0)
        time.sleep(0.04)
        input_.mouse_button("down", button)
        try:
            for i in range(1, 13):
                input_.move_mouse(x0 + (x1 - x0) * i // 12, y0 + (y1 - y0) * i // 12)
                time.sleep(0.025)
        finally:
            input_.mouse_button("up", button)
        return {}
    if act == "scroll":
        if a.get("x") is not None and a.get("y") is not None:
            input_.move_mouse(_i(a, "x"), _i(a, "y"))
            time.sleep(0.03)
        input_.scroll_mouse(-_i(a, "amount"))  # amount > 0 scrolls down (Quartz: positive is up); one unit is one notch
        return {}
    if act == "type":
        input_.type_text(str(a.get("text") or "").replace("\r", ""))
        return {}
    if act == "key":
        mods, main = _mac_key_parts(a.get("keys"))
        try:
            input_.press_key(main, mods)
        except ValueError:
            raise DeskError(f'unknown key "{a.get("keys")}"') from None
        return {}
    if act == "windows":
        from AppKit import NSWorkspace
        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        front_pid = int(front.processIdentifier()) if front else None
        res, seen_front = [], False
        for x in window.list_windows():
            if not x["title"]:
                continue
            focused = x["pid"] == front_pid and not seen_front
            seen_front = seen_front or focused
            res.append({"title": x["title"], "pid": x["pid"], "process": x["className"], "x": x["x"], "y": x["y"],
                        "width": x["width"], "height": x["height"], "minimized": False, "focused": focused})
        return {"windows": res}
    if act == "focus":
        from AppKit import NSRunningApplication
        x = find()
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(x["pid"])
        if app is None or not app.activateWithOptions_(2):  # NSApplicationActivateIgnoringOtherApps
            raise DeskError(f'could not bring "{x["title"]}" forward')
        return {"title": x["title"], "pid": x["pid"]}
    if act == "open":
        import subprocess
        target = a.get("target")
        if not target:
            raise DeskError("target is required")
        done = subprocess.run(["/usr/bin/open", str(target)], capture_output=True, text=True, timeout=30)
        if done.returncode != 0:
            raise DeskError(f'could not open "{target}": {(done.stderr or "").strip() or done.returncode}')
        return {"pid": None}
    raise DeskError(f'no desktop action "{act}"')


def run(a: dict[str, Any]) -> dict[str, Any]:
    if sys.platform == "darwin":
        return run_mac(a)
    from app.plugins import _win32 as w

    buttons = {"right": "Right", "middle": "Middle"}
    act = a.get("action")
    if act == "screenshot":
        from app.plugins._image_util import crop_and_downscale
        if a.get("window") is not None:
            win = _find(w, a)
            x, y, width, height = win["x"], win["y"], win["width"], win["height"]
        else:  # the virtual screen: every monitor
            v = w._virtual_screen()
            x, y, width, height = v["x"], v["y"], v["width"], v["height"]
        if width <= 0 or height <= 0:
            raise DeskError("the window has no size (it may be minimized)")
        full = w._capture_screen_region(x, y, width, height)
        max_width = int(a.get("maxWidth") or 1600)
        pic = crop_and_downscale(full, None, max_width)
        scale = width / pic.width if pic.width != width else 1
        out = a.get("out")
        if not out:
            raise DeskError("out is required")
        pic.save(out, format="PNG")
        cur = w._cursor()
        return {"width": pic.width, "height": pic.height, "originX": x, "originY": y, "scale": scale,
                "screenWidth": width, "screenHeight": height, "cursor": [cur["x"], cur["y"]]}
    if act == "move":
        w._set_cursor(_i(a, "x"), _i(a, "y"))
        return {}
    if act == "click":
        w._set_cursor(_i(a, "x"), _i(a, "y"))
        time.sleep(0.04)
        down, up = w._global_button_flags(buttons.get(str(a.get("button") or "").lower(), "Left"))
        for _ in range(2 if a.get("double") is True else 1):
            w._mouse_event(down)
            w._mouse_event(up)
            time.sleep(0.06)
        return {}
    if act == "drag":
        x0, y0, x1, y1 = _i(a, "x"), _i(a, "y"), _i(a, "toX"), _i(a, "toY")
        down, up = w._global_button_flags(buttons.get(str(a.get("button") or "").lower(), "Left"))
        w._set_cursor(x0, y0)
        time.sleep(0.04)
        w._mouse_event(down)
        for i in range(1, 13):
            w._set_cursor(x0 + (x1 - x0) * i // 12, y0 + (y1 - y0) * i // 12)
            time.sleep(0.025)
        w._mouse_event(up)
        return {}
    if act == "scroll":
        if a.get("x") is not None and a.get("y") is not None:
            w._set_cursor(_i(a, "x"), _i(a, "y"))
            time.sleep(0.03)
        w._mouse_event(w.MOUSEEVENTF_WHEEL, -120 * _i(a, "amount"))  # amount > 0 scrolls down; one unit is one notch
        return {}
    if act == "type":
        text = str(a.get("text") or "").replace("\r", "")
        for k, line in enumerate(text.split("\n")):
            if k:
                _key(w, 0x0D, False)
                _key(w, 0x0D, True)
            if line:
                w.type_text(line, 0)
        return {}
    if act == "key":
        vks = [_vk(w, k) for k in str(a.get("keys") or "").split("+")]
        for v in vks:
            _key(w, v, False)
        for v in reversed(vks):
            _key(w, v, True)
        return {}
    if act == "windows":
        fg = ctypes.windll.user32.GetForegroundWindow()
        res = []
        for x in _windows(w):
            res.append({"title": x["title"], "pid": x["pid"], "process": w._process_name(x["pid"]) or "", "x": x["x"], "y": x["y"],
                        "width": x["width"], "height": x["height"], "minimized": x["minimized"], "focused": x["hwnd"] == fg})
        return {"windows": res}
    if act == "focus":
        x = _find(w, a)
        if x["minimized"]:
            ctypes.windll.user32.ShowWindow(x["hwnd"], 9)
        _key(w, 0x12, False)  # an Alt tap lets this process bring another window forward
        _key(w, 0x12, True)
        ctypes.windll.user32.SetForegroundWindow(x["hwnd"])
        return {"title": x["title"], "pid": x["pid"]}
    if act == "open":
        from app.plugins._win32_chain import _SHELLEXECUTEINFOW
        target = a.get("target")
        if not target:
            raise DeskError("target is required")
        info = _SHELLEXECUTEINFOW(cbSize=ctypes.sizeof(_SHELLEXECUTEINFOW), fMask=0x40, lpFile=str(target), nShow=1)
        if not ctypes.WinDLL("shell32", use_last_error=True).ShellExecuteExW(ctypes.byref(info)):
            raise DeskError(f'could not open "{target}" (GetLastError={ctypes.get_last_error()})')
        pid = None
        if info.hProcess:
            pid = w.kernel32.GetProcessId(info.hProcess) or None
            w.kernel32.CloseHandle(info.hProcess)
        return {"pid": pid}
    raise DeskError(f'no desktop action "{act}"')


def main() -> int:
    if sys.platform not in ("win32", "darwin"):
        print(json.dumps({"ok": False, "error": "the desktop actions of the Ferret tools are for Windows and macOS"}), flush=True)
        return 1
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4))  # per-monitor v2: physical pixels
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    try:
        a = json.loads(os.environ.get("FERRET_DESK") or "{}")
        if not isinstance(a, dict):
            raise DeskError("FERRET_DESK is not an object")
        res = run(a)
        res["ok"] = True
        print(json.dumps(res), flush=True)
        return 0
    except Exception as e:  # noqa: BLE001 -- every failure is the action's answer
        print(json.dumps({"ok": False, "error": str(e) or type(e).__name__}), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
