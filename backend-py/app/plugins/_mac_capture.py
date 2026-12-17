"""macOS screen and window capture (2026-12-02), through the system's own /usr/sbin/screencapture.

A window is captured by its number, covered parts included, as PrintWindow does on Windows. Every image is returned
at point size (a Retina screen's pixels are halved), so that coordinates read off an image are the coordinates
_mac_input clicks at. Needs the Screen Recording permission; without it macOS would silently hand back only the
wallpaper, so that is checked and reported instead.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Any

import Quartz

SETTLE_POLL_MS_DEFAULT = 50
SETTLE_MAX_MS_DEFAULT = 1000

NO_ACCESS = (
    "macOS has not allowed Caroline to see the screen. The owner has to enable Caroline in System Settings > "
    "Privacy & Security > Screen & System Audio Recording, then restart Caroline."
)


class CompositeUnavailable(RuntimeError):
    """Part of the shared interface with _x11_capture; macOS always composites, so it is never raised."""


def available() -> bool:
    return True


def _require_access() -> None:
    if not Quartz.CGPreflightScreenCaptureAccess():
        Quartz.CGRequestScreenCaptureAccess()  # macOS shows its dialog once
        raise RuntimeError(NO_ACCESS)


def displays() -> list[dict[str, int]]:
    """Each display's rectangle in points, the main one first."""
    error, ids, count = Quartz.CGGetActiveDisplayList(32, None, None)
    if error:
        raise RuntimeError(f"Could not list the displays (CoreGraphics error {error}).")
    found = []
    for display_id in list(ids)[:count]:
        b = Quartz.CGDisplayBounds(display_id)
        found.append({"left": int(b.origin.x), "top": int(b.origin.y),
                      "width": int(b.size.width), "height": int(b.size.height)})
    return found


def virtual_screen() -> dict[str, int]:
    found = displays()
    left = min(d["left"] for d in found)
    top = min(d["top"] for d in found)
    return {"left": left, "top": top,
            "width": max(d["left"] + d["width"] for d in found) - left,
            "height": max(d["top"] + d["height"] for d in found) - top}


def _screencapture(args: list[str]) -> Any:
    from PIL import Image

    _require_access()
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "shot.png"
        done = subprocess.run(["/usr/sbin/screencapture", "-x", "-t", "png", *args, str(target)],
                              capture_output=True, text=True, timeout=30)
        if done.returncode != 0 or not target.exists():
            raise RuntimeError(f"screencapture failed: {(done.stderr or '').strip() or done.returncode}")
        with Image.open(target) as image:
            return image.convert("RGB")


def _at_points(image: Any, width: int, height: int) -> Any:
    from PIL import Image

    if width > 0 and height > 0 and image.size != (width, height):
        return image.resize((width, height), Image.LANCZOS)
    return image


def grab_region(left: int, top: int, width: int, height: int) -> Any:
    """A rectangle of the screen, in points, as an RGB Pillow image of that size."""
    image = _screencapture(["-R", f"{int(left)},{int(top)},{int(width)},{int(height)}"])
    return _at_points(image, int(width), int(height))


def grab_screen(monitor: int | None = None) -> Any:
    """One display (0 = the main one), or all of them together when monitor is None."""
    if monitor is None:
        area = virtual_screen()
    else:
        found = displays()
        if not 0 <= monitor < len(found):
            raise RuntimeError(f"There is no monitor {monitor}; this Mac has {len(found)}.")
        area = found[monitor]
    return grab_region(area["left"], area["top"], area["width"], area["height"])


def capture_window(hwnd: str, settle_poll_ms: int | None = None, settle_max_ms: int | None = None) -> Any:
    """The window's whole content as an RGB Pillow image; for a control handle, that control's part of its window.
    settle_* belong to the shared interface (X11 needs them) and are not needed here."""
    from app.plugins import _mac_window

    number, path = _mac_window._parse(hwnd)
    window = _mac_window.get_window_rect(f"0x{number:X}")
    if window["x"] is None:
        raise RuntimeError(f"There is no window {hwnd} (it may have been closed).")
    image = _at_points(_screencapture(["-o", "-l", str(number)]), window["width"], window["height"])
    if path:
        control = _mac_window.get_window_rect(hwnd)
        if control["x"] is None:
            raise RuntimeError(f"There is no control {hwnd} any more.")
        left, top = control["x"] - window["x"], control["y"] - window["y"]
        image = image.crop((left, top, left + control["width"], top + control["height"]))
    return image
