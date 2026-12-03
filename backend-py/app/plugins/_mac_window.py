"""macOS windows (2026-12-02): the analog of _x11_window / _win32's enumeration.

Top-level windows come from the window server (CGWindowList); a window's handle is its window number as a hex string
("0x1A2"). What is inside a window (buttons, fields, lists) comes from the Accessibility tree; such a control's
handle is the window's plus its path in that tree ("0x1A2:0.3.1"), and it can be given to window_info and to the
window-targeted mouse/keyboard tools like a child hwnd on Windows. className is the application's name for a
window and the Accessibility role for a control.

Titles of other applications' windows need the Screen Recording permission, the tree needs Accessibility.
"""

from __future__ import annotations

from typing import Any

import Quartz
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)

_MAX_DEPTH = 40  # a guard against a cyclic tree, far below which real interfaces stay


def _parse(hwnd: str) -> tuple[int, list[int]]:
    head, _, tail = hwnd.partition(":")
    number = int(head, 16) if head.lower().startswith("0x") else int(head)
    return number, [int(p) for p in tail.split(".") if p != ""]


def _raw_windows(include_invisible: bool) -> list[dict[str, Any]]:
    option = Quartz.kCGWindowListOptionAll if include_invisible else (
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements)
    return list(Quartz.CGWindowListCopyWindowInfo(option, Quartz.kCGNullWindowID) or [])


def _record(info: dict[str, Any]) -> dict[str, Any]:
    bounds = info.get("kCGWindowBounds") or {}
    return {
        "hwnd": f"0x{int(info['kCGWindowNumber']):X}",
        "title": str(info.get("kCGWindowName") or ""),
        "className": str(info.get("kCGWindowOwnerName") or ""),
        "pid": int(info.get("kCGWindowOwnerPID") or 0),
        "visible": bool(info.get("kCGWindowIsOnscreen", False)),
        "x": int(bounds.get("X", 0)), "y": int(bounds.get("Y", 0)),
        "width": int(bounds.get("Width", 0)), "height": int(bounds.get("Height", 0)),
    }


def _window_info_raw(number: int) -> dict[str, Any]:
    for info in _raw_windows(True):
        if int(info.get("kCGWindowNumber", -1)) == number:
            return info
    raise ValueError(f"There is no window 0x{number:X} (it may have been closed).")


def list_windows(title_filter: str | None = None, class_name_filter: str | None = None, pid_filter: int | None = None,
                 include_invisible: bool = False) -> list[dict[str, Any]]:
    results = []
    for info in _raw_windows(include_invisible):
        # Layer 0 holds application windows; the others are the menu bar, the Dock, overlays.
        if not include_invisible and int(info.get("kCGWindowLayer", 0)) != 0:
            continue
        rec = _record(info)
        if title_filter and title_filter.lower() not in rec["title"].lower():
            continue
        if class_name_filter and class_name_filter.lower() not in rec["className"].lower():
            continue
        if pid_filter is not None and rec["pid"] != pid_filter:
            continue
        results.append(rec)
    return results


# --- the Accessibility tree --------------------------------------------------------------------------------------


def _attr(element: Any, name: str) -> Any:
    error, value = AXUIElementCopyAttributeValue(element, name, None)
    return value if error == 0 else None


def _rect_of(element: Any) -> dict[str, int | None]:
    position, size = _attr(element, "AXPosition"), _attr(element, "AXSize")
    if position is None or size is None:
        return {"x": None, "y": None, "width": None, "height": None}
    ok_p, point = AXValueGetValue(position, kAXValueCGPointType, None)
    ok_s, extent = AXValueGetValue(size, kAXValueCGSizeType, None)
    if not (ok_p and ok_s):
        return {"x": None, "y": None, "width": None, "height": None}
    return {"x": int(point.x), "y": int(point.y), "width": int(extent.width), "height": int(extent.height)}


def _ax_window(info: dict[str, Any]) -> Any:
    """The Accessibility window of a window-server window: same process, matched by frame and then title."""
    rec = _record(info)
    app = AXUIElementCreateApplication(rec["pid"])
    candidates = list(_attr(app, "AXWindows") or [])
    if not candidates:
        raise RuntimeError(
            f"{rec['className']} gives no Accessibility access to its windows (check that Caroline is enabled in "
            "System Settings > Privacy & Security > Accessibility).")

    def score(window: Any) -> int:
        r = _rect_of(window)
        same_frame = all(r[k] is not None and abs(r[k] - rec[k]) <= 2 for k in ("x", "y", "width", "height"))
        same_title = str(_attr(window, "AXTitle") or "") == rec["title"]
        return (2 if same_frame else 0) + (1 if same_title else 0)

    return max(candidates, key=score)


def _element_at(info: dict[str, Any], path: list[int]) -> Any:
    element = _ax_window(info)
    for index in path:
        children = list(_attr(element, "AXChildren") or [])
        if index >= len(children):
            raise ValueError("That control is no longer there; list the window's children again.")
        element = children[index]
    return element


def _element_record(hwnd: str, element: Any, pid: int) -> dict[str, Any]:
    title = _attr(element, "AXTitle") or _attr(element, "AXDescription")
    value = _attr(element, "AXValue")
    if not title and isinstance(value, str):
        title = value
    enabled = _attr(element, "AXEnabled")
    return {
        "hwnd": hwnd,
        "title": str(title or ""),
        "className": str(_attr(element, "AXRole") or ""),
        "pid": pid,
        "visible": not bool(_attr(element, "AXHidden")),
        "enabled": True if enabled is None else bool(enabled),
        **_rect_of(element),
    }


def window_children(hwnd: str, title_filter: str | None = None, class_name_filter: str | None = None,
                    pid_filter: int | None = None, include_invisible: bool = False) -> list[dict[str, Any]]:
    """Every control inside the window (or inside the given control), nested ones included, as on Windows."""
    number, path = _parse(hwnd)
    info = _window_info_raw(number)
    pid = int(info.get("kCGWindowOwnerPID") or 0)
    results: list[dict[str, Any]] = []

    def walk(element: Any, at: list[int]) -> None:
        if len(at) > _MAX_DEPTH:
            return
        for index, child in enumerate(list(_attr(element, "AXChildren") or [])):
            here = [*at, index]
            rec = _element_record(f"0x{number:X}:{'.'.join(map(str, here))}", child, pid)
            keep = (include_invisible or rec["visible"])
            if title_filter and title_filter.lower() not in rec["title"].lower():
                keep = False
            if class_name_filter and class_name_filter.lower() not in rec["className"].lower():
                keep = False
            if pid_filter is not None and pid_filter != pid:
                keep = False
            if keep:
                results.append(rec)
            walk(child, here)

    walk(_element_at(info, path), path)
    return results


def window_info(hwnd: str) -> dict[str, Any]:
    number, path = _parse(hwnd)
    info = _window_info_raw(number)
    if not path:
        return _record(info)
    rec = _element_record(hwnd, _element_at(info, path), int(info.get("kCGWindowOwnerPID") or 0))
    rec["parent"] = f"0x{number:X}" + (":" + ".".join(map(str, path[:-1])) if len(path) > 1 else "")
    return rec


def get_window_rect(hwnd_or_window: Any) -> dict[str, int | None]:
    if isinstance(hwnd_or_window, dict):
        hwnd_or_window = hwnd_or_window["hwnd"]
    number, path = _parse(hwnd_or_window)
    try:
        info = _window_info_raw(number)
        if path:
            return _rect_of(_element_at(info, path))
    except (ValueError, RuntimeError):
        return {"x": None, "y": None, "width": None, "height": None}
    rec = _record(info)
    return {k: rec[k] for k in ("x", "y", "width", "height")}


def window_for(hwnd: str) -> dict[str, Any]:
    """What _mac_input's send_window_* need: the owning process, the window number, and the control if one is named."""
    number, path = _parse(hwnd)
    info = _window_info_raw(number)
    return {
        "hwnd": hwnd,
        "window_id": number,
        "pid": int(info.get("kCGWindowOwnerPID") or 0),
        "element": _element_at(info, path) if path else None,
    }
