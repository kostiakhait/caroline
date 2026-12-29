"""Takes the secretary's data out of the Ferret programmer's workspace, once (owner, 2026-12-14).

Until then the programmer restored the account's Notes like any new install: the secretary's reminders, memory, settings and skills
arrived in her folder and she ran the reminders (mail reports among them) herself. She is an isolated entity now; what she already
has is moved, never deleted, to a folder next to her workspace. Only how the account pays stays, and her own chats with the person.

Runs before anything reads the workspace (run_server.py). Does nothing in any other Caroline."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from app import tab_profile
from app.logging_setup import log_event

MARKER = "constructor-isolated.json"
# Any of these means the secretary's data came here.
TRACES = ("schedule.json", "vault-backup-state.json", "settings-mirror-state.json")
KEPT_FILES = ("subscription.json", "wizard.json", "visualMode.json", "caroline-settings.json", "codex-rungs.json")


def isolate(workspace_dir: str) -> str | None:
    """The folder the old data was moved to, or None when there was nothing to move."""
    if not tab_profile.process_is_constructor():
        return None
    ws = Path(workspace_dir)
    if (ws / MARKER).exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d%H%M")     # local time, never UTC
    aside = None
    if any((ws / name).exists() for name in TRACES):
        aside = ws.parent / f"secretary-data-removed-{stamp}"
        try:
            ws.rename(aside)
        except OSError as exc:                        # something holds the folder: the next start tries again
            log_event("engine", "constructor_isolation_failed", error=str(exc)[:300])
            return None
        ws.mkdir(parents=True)
        _bring_back(aside, ws)
        log_event("engine", "constructor_isolated", moved_to=str(aside))
    ws.mkdir(parents=True, exist_ok=True)
    (ws / MARKER).write_text(json.dumps({"at": stamp, "moved_to": str(aside) if aside else None}), encoding="utf-8")
    return str(aside) if aside else None


def _bring_back(old: Path, new: Path) -> None:
    for name in KEPT_FILES:
        if (old / name).is_file():
            shutil.copy2(old / name, new / name)
    # Her own chats: the dialogue the person really saw. A background (reminder) tab is never one of them.
    logs = sorted(old.glob("dialogue-log-*.jsonl"))
    if not logs:
        return
    shown = ""
    for log in logs:
        shutil.copy2(log, new / log.name)
        shown += log.read_text(encoding="utf-8", errors="replace")
    if (old / "transcript-journal").is_dir():
        shutil.copytree(old / "transcript-journal", new / "transcript-journal")
    sessions = ""
    for pattern in ("tab-session-*.json", "chat-mode-*.json"):
        for f in old.glob(pattern):
            if "-bg-" not in f.name:
                shutil.copy2(f, new / f.name)
                sessions += f.read_text(encoding="utf-8", errors="replace")
    for folder, wanted in (("openai-transcripts", lambda f: f.stem in sessions), ("uploads", lambda f: f.name in shown)):
        for f in (old / folder).glob("*"):
            if f.is_file() and wanted(f):
                (new / folder).mkdir(exist_ok=True)
                shutil.copy2(f, new / folder / f.name)
