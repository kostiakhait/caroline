"""Shared workspace-directory resolution -- ALL tabs currently share one
workspace dir (see main.py's own WORKSPACE_DIR), matching server.ts's
single-workspace-per-install design. Factored out here so a plugin that
needs it (scheduler) doesn't have to import app.main (would create a
circular import: main -> chat_session -> plugins.loader -> a plugin ->
main)."""

from __future__ import annotations

import os
import sys


def _default_workspace_dir() -> str:
    """Linux port (2026-10-05): %LOCALAPPDATA% is a Windows-only env var --
    os.path.expandvars leaves it literally un-expanded on Linux rather than
    raising, which would have silently produced a bogus literal path. XDG
    Base Directory spec's own fallback chain (XDG_DATA_HOME, else
    ~/.local/share) is the direct Linux analog of "per-user local app data"."""
    if sys.platform == "win32":
        return os.path.expandvars(r"%LOCALAPPDATA%\Caroline\workspace")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Caroline/workspace")
    xdg_data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(xdg_data_home, "caroline", "workspace")


def hosted() -> bool:
    """CAROLINE_HOSTED=1: a program hosts this backend (RoCat). Then every folder comes from the host's variables and nothing is built
    from %APPDATA%, %LOCALAPPDATA% or the home folder, so a standalone Caroline on the same computer is never touched."""
    return os.environ.get("CAROLINE_HOSTED") == "1"


def private_temp_dir() -> str:
    """Where this Caroline keeps what used to go to the shared temp folder (markers, update downloads): the system temp folder, or, hosted,
    a folder of the workspace."""
    if hosted():
        path = os.path.join(WORKSPACE_DIR, "tmp")
        os.makedirs(path, exist_ok=True)
        return path
    import tempfile

    return tempfile.gettempdir()


def _resolve_workspace_dir() -> str:
    given = os.environ.get("CAROLINE_WORKSPACE_DIR")
    if given:
        return given
    if hosted():
        raise RuntimeError("CAROLINE_HOSTED=1 needs CAROLINE_WORKSPACE_DIR: a hosted Caroline never falls back to a folder of the standalone one")
    return _default_workspace_dir()


WORKSPACE_DIR = _resolve_workspace_dir()
