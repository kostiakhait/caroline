"""The introduction Caroline gives once, when the models of her animation have arrived (2026-12-18, the owner's order): about a
minute and a half, pre-recorded (intro_audio/<language>.mp3 from tools/make_intro_audio.py), in the language of the interface,
played as an animated speech on the transparent window of the visual mode. Said once per installation."""

from __future__ import annotations

import base64
import json
import locale
import os
import sys
from pathlib import Path

from app.logging_setup import log_event

AUDIO_DIR = Path(__file__).resolve().parent.parent / "intro_audio"
FLAG = "intro-played.json"


def interface_language() -> str:
    """ISO 639-1 code of RoCat's interface language: its own choice (Local State) or the system's."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        try:
            state = json.loads((Path(local) / "RoCat" / "User Data" / "Local State").read_text(encoding="utf-8"))
            if code := (state.get("intl") or {}).get("app_locale"):
                return str(code).replace("_", "-").split("-")[0].lower()
        except (OSError, ValueError):
            pass
    try:
        if sys.platform == "win32":
            import ctypes

            buf = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, 85):
                return buf.value.split("-")[0].lower()
        elif sys.platform == "darwin":
            import subprocess

            out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=5).stdout
            for line in out.splitlines():
                if line.strip().strip('(),"'):
                    return line.strip().strip('(),"').replace("_", "-").split("-")[0].lower()
        else:
            if code := (locale.getlocale()[0] or ""):
                return code.split("_")[0].lower()
    except Exception:  # noqa: BLE001 -- English then
        pass
    return "en"


def audio_for(language: str) -> Path | None:
    for code in ("nb" if language in ("no", "nn") else language, "en"):
        path = AUDIO_DIR / f"{code}.mp3"
        if path.is_file():
            return path
    return None


def due(workspace_dir: str) -> bool:
    return not (Path(workspace_dir) / FLAG).exists()


def message(workspace_dir: str, language: str | None = None) -> dict | None:
    """The play_speech event of the introduction, or None when it was given already or there is no recording."""
    if not due(workspace_dir):
        return None
    path = audio_for(language or interface_language())
    if path is None:
        return None
    (Path(workspace_dir) / FLAG).write_text(json.dumps({"language": path.stem}), encoding="utf-8")
    log_event("engine", "intro_played", language=path.stem)
    return {"type": "play_speech", "text": "", "animated": True, "audioBase64": base64.b64encode(path.read_bytes()).decode()}
