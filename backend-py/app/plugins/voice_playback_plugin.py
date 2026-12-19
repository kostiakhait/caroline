"""speak_text -- on-demand voice playback (and, with animated=true, the
talking-head Visual Mode animation) for text the model chooses to say aloud,
independent of whether the user spoke to Caroline by voice.

Synthesis reuses voice_api.synthesize_speech (in-process edge-tts, Camerlengo
fallback). The audio goes to the page as a play_speech event; chat.js queues
it on the same speech queue every other reply uses.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from app.logging_setup import log_event
from app.plugins.loader import Plugin, PluginTool
from app.plugins.voice_api import clean_text_for_speech, synthesize_speech
from app.session_context import get_send


async def speak_text(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    text = str(args.get("text") or "").strip()
    if not text:
        raise ValueError("text must be a non-empty string")
    animated = bool(args.get("animated"))
    spoken = await clean_text_for_speech(text)
    audio_b64 = await synthesize_speech(spoken, voice=str(args.get("voice") or "Nova"))
    if not audio_b64:
        raise RuntimeError("speech synthesis returned no audio")
    send = get_send()
    await send({"type": "play_speech", "text": spoken, "animated": animated, "audioBase64": audio_b64})
    log_event("plugin:voice-playback", "speak_text_sent", text_len=len(spoken), animated=animated)
    return {"text": "Playing it now" + (" with the animated talking-head." if animated else ".")}


SIGNALS = ("beep", "chime", "alarm")
SIGNAL_DIR = Path(__file__).resolve().parent.parent / "signal_audio"   # app/signal_audio: a package copies app/ whole


async def sound_signal(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    kind = str(args.get("kind") or "beep").strip().lower()
    if kind not in SIGNALS:
        raise ValueError(f"kind must be one of {', '.join(SIGNALS)}")
    count = min(5, max(1, int(args.get("count") or 1)))
    clip = (SIGNAL_DIR / f"{kind}.mp3").read_bytes()
    send = get_send()
    for _ in range(count):   # each one goes through the page's speech queue: one after the other, the sound switched on for it
        await send({"type": "play_speech", "text": "", "animated": False, "audioBase64": base64.b64encode(clip).decode()})
    log_event("plugin:voice-playback", "sound_signal_sent", kind=kind, count=count)
    return {"text": f"Played the {kind} signal" + (f" {count} times." if count > 1 else ".")}


PLUGIN = Plugin(
    name="voice-playback",
    usage_instructions=(
        "Use speak_text when the user asks you to say something out loud, read a passage aloud, or play a spoken "
        "message -- it plays immediately, whether or not they spoke to you by voice. Pass animated=true only when "
        "they explicitly want the animated talking-head video, not for ordinary spoken replies. Use sound_signal for a "
        "plain sound without words (a beep, a chime, an alarm) when the user asks to be signalled or called by sound."
    ),
    tools=[
        PluginTool(
            "speak_text",
            "Plays the given text aloud through Caroline's voice. With animated=true, plays it as the animated "
            "talking-head video instead of plain audio.",
            {"text": str, "voice": str | None, "animated": bool | None},
            speak_text,
        ),
        PluginTool(
            "sound_signal",
            "Plays a short sound signal (no words): kind is beep (default), chime (a pleasant two-note ding) or alarm "
            "(urgent); count 1-5 repeats it. The sound of the machine is switched on and raised for it, as for speech.",
            {"kind": str | None, "count": int | None},
            sound_signal,
        ),
    ],
)
