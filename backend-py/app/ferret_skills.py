"""The Ferret engine's agent skills: shipped with the desktop app (backend-py/ferret-skills.zip, taken from the site
when the app is built) and refreshed from the site at start and then every hour.

They live in <workspace>/Skills/ferret-engine/, one folder per skill, replaced as a whole: this folder is the site's,
not a place for the user's own skills. The library's version number does not change between publications, so what is
new is told by the server's ETag/Last-Modified (an unchanged library is not downloaded again) and the zip's sha256."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from app import skill_import
from app.logging_setup import log_event

URL = "https://ferret3d.com/help/skills/ferret-skills.zip"
FOLDER = "ferret-engine"
ROUTER = "ferret"  # the skill that maps a task to the others; the only one listed in the catalog
STATE_FILE = ".library.json"
INTERVAL_S = 3600.0
BUNDLED_ZIP = Path(__file__).resolve().parent.parent / "ferret-skills.zip"

_lock = asyncio.Lock()


def library_dir(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "Skills" / FOLDER


def read_state(workspace_dir: str) -> dict[str, Any]:
    try:
        return json.loads((library_dir(workspace_dir) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(folder: Path, state: dict[str, Any]) -> None:
    (folder / STATE_FILE).write_text(json.dumps(state, indent=1), encoding="utf-8")


def install_zip(workspace_dir: str, archive: Path, extra: dict[str, Any] | None = None) -> int:
    """Replaces the library with the archive's skills; returns how many. A broken archive leaves the old one."""
    target = library_dir(workspace_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ferret-", dir=target.parent) as tmp:
        work = Path(tmp) / "x"
        work.mkdir()
        skill_import.extract_zip_safely(archive, work)
        root = work / "ferret-skills" if (work / "ferret-skills").is_dir() else work
        count = sum(1 for p in root.iterdir() if (p / "SKILL.md").is_file())
        if not count or not (root / ROUTER / "SKILL.md").is_file():
            raise ValueError("this is not the Ferret skill library: no skills in the archive")
        state = {"sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "count": count,
                 "installed": datetime.now().isoformat(timespec="seconds"), **(extra or {})}
        _write_state(root, state)
        old = Path(tmp) / "old"
        if target.exists():
            target.rename(old)
        try:
            root.rename(target)
        except OSError:
            if old.exists():
                old.rename(target)
            raise
    log_event("engine", "ferret_skills_installed", count=count, sha256=state["sha256"][:12])
    return count


def seed(workspace_dir: str) -> None:
    """The shipped library, when there is none yet (a fresh install, possibly offline)."""
    if library_dir(workspace_dir).exists() or not BUNDLED_ZIP.is_file():
        return
    try:
        install_zip(workspace_dir, BUNDLED_ZIP, {"source": "installer"})
    except Exception as exc:  # noqa: BLE001 -- the app must start without them
        log_event("engine", "ferret_skills_seed_failed", error=str(exc)[:200])


async def update(workspace_dir: str) -> dict[str, Any]:
    """Takes the site's library if it differs from the installed one: {updated, count} (raises on a failure)."""
    async with _lock:
        state = read_state(workspace_dir)
        headers = {}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        if state.get("lastModified"):
            headers["If-Modified-Since"] = state["lastModified"]
        async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
            resp = await client.get(URL, headers=headers)
        if resp.status_code == 304:
            return {"updated": False, "count": state.get("count", 0)}
        resp.raise_for_status()
        server = {"source": URL, "etag": resp.headers.get("etag"), "lastModified": resp.headers.get("last-modified")}
        if hashlib.sha256(resp.content).hexdigest() == state.get("sha256"):
            _write_state(library_dir(workspace_dir), {**state, **server})
            return {"updated": False, "count": state.get("count", 0)}

        def apply() -> int:
            with tempfile.TemporaryDirectory() as tmp:
                archive = Path(tmp) / "ferret-skills.zip"
                archive.write_bytes(resp.content)
                return install_zip(workspace_dir, archive, server)

        return {"updated": True, "count": await asyncio.to_thread(apply)}


async def run_forever(workspace_dir: str) -> None:
    while True:
        try:
            await update(workspace_dir)
        except Exception as exc:  # noqa: BLE001 -- offline is normal; the next hour tries again
            log_event("engine", "ferret_skills_update_failed", error=str(exc)[:200])
        await asyncio.sleep(INTERVAL_S)
