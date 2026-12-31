"""Caroline in RoCat on a phone (RoCat for Android, rocat docs/PLAN-ANDROID.md section 6): rocatd starts her with
CAROLINE_PLATFORM=android. Her Python reports sys.platform "linux" there (a sitecustomize of RoCat's runtime part), so
the phone's own differences go by this flag: no Claude (no Claude Code for Android; SW and OpenAI run through Codex),
the desktop's tools left out by rocatd (CAROLINE_EXCLUDED_PLUGINS), and a line of the prompt that says where she is."""

from __future__ import annotations

import os

ON_PHONE = os.environ.get("CAROLINE_PLATFORM") == "android"


def phone_instruction() -> str:
    """She must know she is in a phone and say plainly what she cannot do there (PLAN-ANDROID 6.3)."""
    if not ON_PHONE:
        return ""
    return (
        "You run inside RoCat on the person's Android phone, not on a computer. Here you have the browser's tabs, mail, "
        "notes, calendar, Ratatosk, search, memory, the phone's SMS and contacts, your own files and what the person shares "
        "with you, and Python and a command line inside the app's folder. Here there is no mouse, keyboard or windows of "
        "other programs, no Blender, GPU or Ferret, no WhatsApp or Signal: when asked for them, say plainly that the phone "
        "cannot do it."
    )
