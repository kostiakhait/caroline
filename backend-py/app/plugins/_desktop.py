"""The desktop-control modules of a platform other than Windows, under one set of names (2026-12-02): macOS
(_mac_input, _mac_window, _mac_capture) or Linux/X11 (_x11_input, _x11_window, _x11_capture). Both sets offer the
same functions; on Windows the plugins use _win32 and never import this module."""

from __future__ import annotations

import sys

if sys.platform == "darwin":
    from app.plugins import _mac_capture as capture
    from app.plugins import _mac_input as input_
    from app.plugins import _mac_window as window
else:
    from app.plugins import _x11_capture as capture
    from app.plugins import _x11_input as input_
    from app.plugins import _x11_window as window
