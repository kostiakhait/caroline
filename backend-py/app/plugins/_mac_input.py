"""macOS mouse and keyboard (2026-12-02): Quartz events, in-process through pyobjc. Same function names as
_x11_input, so the automation plugins and the chain interpreter use either through app.plugins._desktop.

Coordinates are screen points (the unit of CGEvent and of _mac_capture's images, so a position read off a
screenshot is the position to click). Posting events needs the Accessibility permission: without it macOS drops
them silently, so every entry point checks and says so instead.

send_window_*: events posted to the owning process (CGEventPostToPid) without moving the pointer or changing the
front application -- the analog of Windows posted messages, with the same caveat: an application may ignore input
that did not arrive while it was active.
"""

from __future__ import annotations

import time
from typing import Any

import Quartz
from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

_BUTTONS = {
    "left": (Quartz.kCGMouseButtonLeft, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp,
             Quartz.kCGEventLeftMouseDragged),
    "right": (Quartz.kCGMouseButtonRight, Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp,
              Quartz.kCGEventRightMouseDragged),
    "middle": (Quartz.kCGMouseButtonCenter, Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp,
               Quartz.kCGEventOtherMouseDragged),
}
_held_buttons: list[str] = []
_last_click: tuple[float, int, int, str, int] = (0.0, 0, 0, "", 0)

NO_ACCESS = (
    "macOS has not allowed Caroline to control the computer. The owner has to enable Caroline in System Settings > "
    "Privacy & Security > Accessibility; nothing was clicked or typed."
)


def _require_access() -> None:
    # With the prompt option macOS itself offers to open the settings pane, once.
    if not AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}):
        raise RuntimeError(NO_ACCESS)


def _post(event: Any, pid: int | None = None) -> None:
    if pid is None:
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
    else:
        Quartz.CGEventPostToPid(pid, event)
    time.sleep(0.008)  # the window server drops events fired back to back


def _button(name: str | None) -> str:
    n = (name or "left").strip().lower()
    return n if n in _BUTTONS else "left"


def get_mouse_position() -> dict[str, int]:
    p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return {"x": int(round(p.x)), "y": int(round(p.y))}


def _mouse_event(kind: int, x: int, y: int, button: int, click_state: int = 0, pid: int | None = None,
                 window_id: int | None = None) -> None:
    event = Quartz.CGEventCreateMouseEvent(None, kind, (float(x), float(y)), button)
    if click_state:
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, click_state)
    if window_id is not None:
        Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventWindowUnderMousePointer, window_id)
        Quartz.CGEventSetIntegerValueField(
            event, Quartz.kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent, window_id)
    _post(event, pid)


def move_mouse(x: int, y: int) -> None:
    _require_access()
    if _held_buttons:  # a move with a button held is a drag to macOS
        button, _down, _up, dragged = _BUTTONS[_held_buttons[-1]]
        _mouse_event(dragged, x, y, button)
    else:
        _mouse_event(Quartz.kCGEventMouseMoved, x, y, Quartz.kCGMouseButtonLeft)


def click_mouse(x: int, y: int, button: str | None = None) -> None:
    global _last_click
    move_mouse(x, y)
    name = _button(button)
    code, down, up, _dragged = _BUTTONS[name]
    when, lx, ly, lname, count = _last_click
    # A second click at the same place soon after the first is a double click, which macOS tells apart by this field.
    state = count + 1 if (name == lname and (x, y) == (lx, ly) and time.monotonic() - when < 0.5) else 1
    _mouse_event(down, x, y, code, state)
    _mouse_event(up, x, y, code, state)
    _last_click = (time.monotonic(), x, y, name, state)


def mouse_button(action: str, button: str | None = None) -> None:
    _require_access()
    name = _button(button)
    code, down, up, _dragged = _BUTTONS[name]
    pos = get_mouse_position()
    pressing = action == "down"
    _mouse_event(down if pressing else up, pos["x"], pos["y"], code, 1)
    if pressing:
        _held_buttons.append(name)
    elif name in _held_buttons:
        _held_buttons.remove(name)


def scroll_mouse(amount: int, horizontal: bool = False) -> None:
    """Positive scrolls up/right, negative down/left, one wheel notch each."""
    _require_access()
    step = 1 if amount > 0 else -1
    for _ in range(abs(int(amount))):
        if horizontal:
            event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, 0, -step)
        else:
            event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, step)
        _post(event)


# --- keys --------------------------------------------------------------------------------------------------------
# Virtual key codes name physical keys (US positions), so a shortcut such as Cmd+C works under any input language.
_LETTERS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
}
_NAMED_KEYS: dict[str, int] = {
    "enter": 36, "return": 36, "escape": 53, "esc": 53, "tab": 48, "backspace": 51, "space": 49, "spacebar": 49,
    "capslock": 57, "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116,
    "pagedown": 121, "insert": 114, "delete": 117, "del": 117,
    "ctrl": 59, "control": 59, "lctrl": 59, "rctrl": 62, "shift": 56, "lshift": 56, "rshift": 60,
    "alt": 58, "option": 58, "opt": 58, "lalt": 58, "ralt": 61,
    "cmd": 55, "command": 55, "meta": 55, "win": 55, "windows": 55, "lwin": 55, "rwin": 54,
    "fn": 63, "menu": 110,
    "numpad0": 82, "numpad1": 83, "numpad2": 84, "numpad3": 85, "numpad4": 86, "numpad5": 87, "numpad6": 88,
    "numpad7": 89, "numpad8": 91, "numpad9": 92, "multiply": 67, "add": 69, "subtract": 78, "decimal": 65,
    "divide": 75, "numlock": 71,
    "semicolon": 41, "equals": 24, "comma": 43, "minus": 27, "period": 47, "slash": 44, "backtick": 50,
    "grave": 50, "openbracket": 33, "backslash": 42, "closebracket": 30, "quote": 39,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79, "f19": 80,
    "f20": 90, "printscreen": 105, "scrolllock": 107, "pause": 113,
}
_MODIFIER_FLAGS = {
    55: Quartz.kCGEventFlagMaskCommand, 54: Quartz.kCGEventFlagMaskCommand,
    56: Quartz.kCGEventFlagMaskShift, 60: Quartz.kCGEventFlagMaskShift,
    58: Quartz.kCGEventFlagMaskAlternate, 61: Quartz.kCGEventFlagMaskAlternate,
    59: Quartz.kCGEventFlagMaskControl, 62: Quartz.kCGEventFlagMaskControl,
    63: Quartz.kCGEventFlagMaskSecondaryFn,
}
_held_modifiers: set[int] = set()


def resolve_keysym(key: str) -> int:
    """The virtual key code of a key name (the same names as on Windows and Linux; plus Cmd and Option)."""
    n = key.strip().lower()
    if n in _NAMED_KEYS:
        return _NAMED_KEYS[n]
    if n in _LETTERS:
        return _LETTERS[n]
    raise ValueError(f'Unknown key name: "{key}"')


def _flags(extra: set[int] | None = None) -> int:
    value = 0
    for code in _held_modifiers | (extra or set()):
        value |= _MODIFIER_FLAGS.get(code, 0)
    return value


def _key_event(code: int, press: bool, flags: int, pid: int | None = None) -> None:
    event = Quartz.CGEventCreateKeyboardEvent(None, code, press)
    Quartz.CGEventSetFlags(event, flags)
    _post(event, pid)


def key_down(key: str) -> None:
    _require_access()
    code = resolve_keysym(key)
    if code in _MODIFIER_FLAGS:
        _held_modifiers.add(code)
    _key_event(code, True, _flags())


def key_up(key: str) -> None:
    _require_access()
    code = resolve_keysym(key)
    _held_modifiers.discard(code)
    _key_event(code, False, _flags())


def _combo(key: str, modifiers: list[str] | None, pid: int | None = None) -> None:
    mods = [resolve_keysym(m) for m in (modifiers or [])]
    main = resolve_keysym(key)
    down: set[int] = set()
    for code in mods:
        down.add(code)
        _key_event(code, True, _flags(down), pid)
    _key_event(main, True, _flags(down), pid)
    _key_event(main, False, _flags(down), pid)
    for code in reversed(mods):
        down.discard(code)
        _key_event(code, False, _flags(down), pid)


def press_key(key: str, modifiers: list[str] | None = None) -> None:
    _require_access()
    _combo(key, modifiers)


def _type(text: str, pid: int | None = None) -> None:
    """Each character is sent as its Unicode text, whatever the input language; newline and tab as their keys."""
    for ch in text:
        if ch in "\r\n":
            _combo("enter", None, pid)
            continue
        if ch == "\t":
            _combo("tab", None, pid)
            continue
        units = len(ch.encode("utf-16-le")) // 2
        for press in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, press)
            Quartz.CGEventSetFlags(event, 0)
            Quartz.CGEventKeyboardSetUnicodeString(event, units, ch)
            _post(event, pid)


def type_text(text: str) -> None:
    _require_access()
    _type(text)


# --- window-targeted input ---------------------------------------------------------------------------------------
# `window` is _mac_window.window_for()'s target: {"pid", "window_id", "element"}.


def _focus_element(window: dict[str, Any]) -> None:
    element = window.get("element")
    if element is not None:
        from ApplicationServices import AXUIElementSetAttributeValue

        AXUIElementSetAttributeValue(element, "AXFocused", True)


def send_window_button(window: dict[str, Any], x: int, y: int, root_x: int, root_y: int, press: bool,
                       button: str | None = None) -> None:
    _require_access()
    code, down, up, _dragged = _BUTTONS[_button(button)]
    _mouse_event(down if press else up, root_x, root_y, code, 1, window["pid"], window["window_id"])


def send_window_click(window: dict[str, Any], x: int, y: int, root_x: int, root_y: int,
                      button: str | None = None) -> None:
    send_window_button(window, x, y, root_x, root_y, True, button)
    send_window_button(window, x, y, root_x, root_y, False, button)


def send_window_text(window: dict[str, Any], text: str) -> None:
    _require_access()
    _focus_element(window)
    _type(text, window["pid"])


def send_window_combo(window: dict[str, Any], key: str, modifiers: list[str] | None = None) -> None:
    _require_access()
    _focus_element(window)
    _combo(key, modifiers, window["pid"])
