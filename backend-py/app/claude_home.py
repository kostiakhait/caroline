"""Caroline's own Claude Code home (the owner, 2026-12-26: Caroline is fully autonomous, obeys only her own rules, and takes
nothing from Claude but the subscription).

Without this, every claude.exe she starts runs in the Windows user's own ~/.claude: the CLI loads that user's CLAUDE.md,
settings.json (hooks, permissions, skills, plugins), ~/.claude.json and its auto-memory, and puts them into her context next
to her own prompt. Confirmed live 2026-12-26: a RoCat tab's transcript carried the machine owner's global CLAUDE.md word for
word, and she answered by its rules ("another session is doing that").

So the CLI gets a home of its own in her workspace (CLAUDE_CONFIG_DIR): its own sign-in to the subscription, its own
.claude.json, its own transcripts. It is set in this process's environment, which every claude.exe she starts inherits
(the chat engine, `claude auth`, `claude mcp`, the memory search). The CLI's auto-memory is switched off: Caroline's
memory is her own (Notes), never the CLI's. setting_sources=[] at every ClaudeAgentOptions does the rest (no user or
project CLAUDE.md / settings, not even ones in the folders above the workspace).

CAROLINE_CLAUDE_CONFIG_DIR, when set by a host, names the folder instead."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from app.logging_setup import log_event

_FOLDER_NAME = "claude-config"


def claude_config_dir(workspace_dir: str) -> Path:
    given = os.environ.get("CAROLINE_CLAUDE_CONFIG_DIR")
    return Path(given) if given else Path(workspace_dir) / _FOLDER_NAME


def project_slug(workspace_dir: str) -> str:
    """Claude Code's own project-dir slugging: every character that isn't an ASCII letter or digit becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", workspace_dir)


def _move_transcripts_from_user_home(workspace_dir: str, home: Path) -> None:
    """Once: the tabs' transcripts the CLI wrote into the user's ~/.claude/projects before this change move into her own
    home, so every tab resumes its own session. Moved (same drive: a rename), not copied; on failure copied."""
    slug = project_slug(workspace_dir)
    old = Path.home() / ".claude" / "projects" / slug
    new = home / "projects" / slug
    if new.exists() or not old.is_dir() or old.resolve() == new.resolve():
        return
    new.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(old, new)
        log_event("engine", "claude_transcripts_moved", source=str(old), target=str(new))
    except OSError as exc:
        log_event("engine", "claude_transcripts_move_failed", error=str(exc))
        shutil.copytree(old, new, ignore=shutil.ignore_patterns("memory"))
        log_event("engine", "claude_transcripts_copied", source=str(old), target=str(new))


def apply(workspace_dir: str) -> Path:
    """Called once at startup, before any claude.exe is started."""
    home = claude_config_dir(workspace_dir)
    home.mkdir(parents=True, exist_ok=True)
    os.environ["CLAUDE_CONFIG_DIR"] = str(home)
    os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    try:
        _move_transcripts_from_user_home(workspace_dir, home)
    except Exception as exc:
        log_event("engine", "claude_transcripts_migration_failed", error=str(exc))
    log_event("engine", "claude_home_applied", home=str(home))
    return home
