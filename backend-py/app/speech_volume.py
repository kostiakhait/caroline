"""The machine's sound while Caroline speaks (2026-12-18, the owner's order): for the time of any of her spoken lines,
animated or not, the sound is switched on and the volume is at least 50%. A volume above 50% is left as it is. When she
has finished, what was changed is put back -- unless the person has touched it meanwhile.

Windows: the default playback device through Core Audio (ctypes, no extra package). macOS: osascript. Elsewhere nothing."""

from __future__ import annotations

import asyncio
import subprocess
import sys

from app.logging_setup import log_event

MINIMUM = 0.5
_speaking: set[str] = set()      # tabs whose speech queue is running
_saved: dict | None = None       # what was there before: {"volume", "muted", "set_volume", "set_muted"}


# -- the platforms ---------------------------------------------------------------------------------------------------------------
def _win_endpoint():
    import ctypes
    from ctypes import POINTER, byref, c_float, c_int, c_void_p, wintypes

    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 2)

    class GUID(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

    def guid(text: str) -> GUID:
        g = GUID()
        ole32.CLSIDFromString(text, byref(g))
        return g

    def call(obj, index, restype, *args):
        vtbl = ctypes.cast(ctypes.cast(obj, POINTER(c_void_p))[0], POINTER(c_void_p))
        proto = ctypes.WINFUNCTYPE(restype, c_void_p, *[a for a, _ in args])
        return proto(vtbl[index])(obj, *[v for _, v in args])

    enumerator = c_void_p()
    if ole32.CoCreateInstance(byref(guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")), None, 23,
                              byref(guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")), byref(enumerator)) != 0:
        raise OSError("no audio device enumerator")
    device = c_void_p()
    if call(enumerator, 4, ctypes.HRESULT, (c_int, 0), (c_int, 0), (POINTER(c_void_p), byref(device))) not in (0, None):
        raise OSError("no default playback device")
    endpoint = c_void_p()
    call(device, 3, ctypes.HRESULT, (POINTER(GUID), byref(guid("{5CDF2C82-841E-4546-9722-0CF74078229A}"))), (wintypes.DWORD, 23),
         (c_void_p, None), (POINTER(c_void_p), byref(endpoint)))

    class Endpoint:
        def get(self) -> tuple[float, bool]:
            vol, mute = c_float(), c_int()
            call(endpoint, 9, ctypes.HRESULT, (POINTER(c_float), byref(vol)))
            call(endpoint, 15, ctypes.HRESULT, (POINTER(c_int), byref(mute)))
            return float(vol.value), bool(mute.value)

        def set_volume(self, value: float) -> None:
            call(endpoint, 7, ctypes.HRESULT, (c_float, value), (c_void_p, None))

        def set_muted(self, muted: bool) -> None:
            call(endpoint, 14, ctypes.HRESULT, (c_int, int(muted)), (c_void_p, None))

    return Endpoint()


def _osascript(script: str) -> str:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5).stdout.strip()


def _get() -> tuple[float, bool] | None:
    if sys.platform == "win32":
        return _win_endpoint().get()
    if sys.platform == "darwin":
        volume = float(_osascript("output volume of (get volume settings)") or 0) / 100
        return volume, _osascript("output muted of (get volume settings)") == "true"
    return None


def _set(volume: float | None = None, muted: bool | None = None) -> None:
    if sys.platform == "win32":
        endpoint = _win_endpoint()
        if volume is not None:
            endpoint.set_volume(volume)
        if muted is not None:
            endpoint.set_muted(muted)
    elif sys.platform == "darwin":
        if volume is not None:
            _osascript(f"set volume output volume {round(volume * 100)}")
        if muted is not None:
            _osascript(f"set volume output muted {'true' if muted else 'false'}")


# -- the rule ---------------------------------------------------------------------------------------------------------------------
def plan(volume: float, muted: bool) -> dict:
    """What to change for speech: the sound on, and at least MINIMUM. Nothing changes above it."""
    return {"set_muted": muted, "set_volume": volume < MINIMUM}


def _raise() -> None:
    global _saved
    state = _get()
    if state is None:
        return
    volume, muted = state
    todo = plan(volume, muted)
    _saved = {"volume": volume, "muted": muted, **todo}
    if todo["set_muted"]:
        _set(muted=False)
    if todo["set_volume"]:
        _set(volume=MINIMUM)
    if todo["set_muted"] or todo["set_volume"]:
        log_event("engine", "speech_volume_raised", was=round(volume, 2), muted=muted)


def _restore() -> None:
    global _saved
    saved, _saved = _saved, None
    if not saved:
        return
    state = _get()
    if state is None:
        return
    volume, muted = state
    # only what we changed, and only if the person has not changed it since
    if saved["set_volume"] and abs(volume - MINIMUM) < 0.015:
        _set(volume=saved["volume"])
    if saved["set_muted"] and not muted:
        _set(muted=True)
    log_event("engine", "speech_volume_restored", volume=round(saved["volume"], 2), muted=saved["muted"])


async def speech_state(tab_id: str, speaking: bool) -> None:
    """Called for every report of a chat page's speech queue (speech_state). Never raises: a machine without
    a controllable sound device simply plays at the volume it has."""
    was_silent = not _speaking
    (_speaking.add if speaking else _speaking.discard)(tab_id)
    try:
        if speaking and was_silent:
            await asyncio.to_thread(_raise)
        elif not speaking and not _speaking:
            await asyncio.to_thread(_restore)
    except Exception as exc:  # noqa: BLE001
        log_event("engine", "speech_volume_failed", error=str(exc)[:200])
