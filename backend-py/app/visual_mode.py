"""Ports backend/src/visualMode.ts -- Settings' Visual Mode toggle plus
resolving which .xcfa talking-head model (if any) backs it for the current
persona. Rendering itself is a separate, untouched feature living in the
WPF shell (VisualModeManager) -- this module only owns the on/off setting
and which model file to point it at.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Literal

from app.logging_setup import log_event
from app.persona import get_persona
from app.session_context import get_send

VisualModelSource = Literal["caroline", "peter"]

# Per explicit instruction (2026-10-05): these models are tens of GB and
# account for ~90% of a fresh install's disk footprint, yet most users never
# turn Visual Mode on -- CarolineInstaller used to fetch all four
# unconditionally regardless. Now downloaded on demand, triggered by
# enabling the Settings toggle (see main.py's visual_mode_set), the exact
# same resumable/verified mechanism Windows/Caroline/Native/
# VisualModelDownloader.cs already uses for a purchased model -- just
# pointed at this base instead of the purchasable catalog's CDN (see
# plugins/visual_models_plugin.py's own docstring for why those are
# deliberately separate subtrees of the same host). Matches
# Windows/CarolineInstaller/ModelsInfo.cs's own (now-removed) BaseUrl.
BUILTIN_MODELS_BASE_URL = "https://downloader.multi-portal.org/apps/caroline/models"
BUILTIN_MODEL_NAMES = frozenset({"CarolineA", "CarolineB", "PeterA", "PeterB"})

# Models are downloaded as .fxa (a tenth of the size of the .xcfa of the same voice, the same picture; 2026-12-05). A machine
# that still holds the old .xcfa keeps using it until the .fxa has arrived and been verified; then the .xcfa is removed.
MODEL_EXT = ".fxa"
LEGACY_MODEL_EXT = ".xcfa"


def model_file(name: str) -> Path | None:
    """The file that backs a model now: its .fxa, else a legacy .xcfa, else None."""
    base = Path(models_dir())
    for ext in (MODEL_EXT, LEGACY_MODEL_EXT):
        if (base / f"{name}{ext}").exists():
            return base / f"{name}{ext}"
    return None


def drop_legacy_model(name: str) -> bool:
    """Removes the old .xcfa of a model whose .fxa is on disk. True if one was removed."""
    base = Path(models_dir())
    old = base / f"{name}{LEGACY_MODEL_EXT}"
    if (base / f"{name}{MODEL_EXT}").exists() and old.exists():
        old.unlink()
        log_event("engine", "visual_model_legacy_removed", model_name=name)
        return True
    return False


def _settings_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "visualMode.json"


def _load_settings(workspace_dir: str) -> dict:
    path = _settings_path(workspace_dir)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log_event("engine", "visual_mode_load_settings_failed", error=str(exc))
        return {}


def is_visual_mode_enabled(workspace_dir: str) -> bool:
    """Default FALSE (per explicit instruction, 2026-10-05, superseding the
    old "по умолчанию он включен" default) -- the models are tens of GB and
    the installer no longer fetches them unconditionally (see
    BUILTIN_MODELS_BASE_URL's own doc comment), so defaulting to enabled
    would just leave the toggle on with nothing downloaded. Only affects a
    workspace that has never written visualMode.json at all -- an existing
    user's own persisted choice (this file already exists for them) is
    untouched either way."""
    enabled = _load_settings(workspace_dir).get("enabled", False)
    log_event("engine", "visual_mode_is_enabled", enabled=enabled)
    return bool(enabled)


def set_visual_mode_enabled(workspace_dir: str, enabled: bool) -> None:
    log_event("engine", "visual_mode_set_enabled", enabled=enabled)
    data = _load_settings(workspace_dir)
    data["enabled"] = enabled
    data.pop("enableWhenReady", None)  # the choice is made: nothing is waiting for the download any more
    _settings_path(workspace_dir).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def set_enable_when_ready(workspace_dir: str, waiting: bool) -> None:
    """The Settings toggle was turned on while the models were still missing: Visual Mode is switched on once they have
    arrived (see main.py's visual_model_download_done). Kept apart from `enabled`, so that the background download of the
    models (which runs whether or not Visual Mode is on) never switches the feature on by itself."""
    data = _load_settings(workspace_dir)
    if waiting:
        data["enableWhenReady"] = True
    else:
        data.pop("enableWhenReady", None)
    _settings_path(workspace_dir).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def is_enable_when_ready(workspace_dir: str) -> bool:
    return bool(_load_settings(workspace_dir).get("enableWhenReady", False))


def models_dir() -> str:
    """CAROLINE_MODELS_DIR is set by BackendProcess.cs on every spawn -- models
    live as a sibling of the app dir, tens of GB each, installed once by
    CarolineInstaller, never re-downloaded on a routine app update. Falls
    back to the dev-tree-relative guess when the env var is unset/missing --
    covers a plain source-tree dev run. Public (not _models_dir) -- also
    used by visual_models_plugin.py to know where a purchased model's
    downloaded file should land/already exist."""
    from_env = os.environ.get("CAROLINE_MODELS_DIR")
    # (2026-10-27) Used whether or not the folder exists yet: it is created by the first download, and the models now come in
    # the background on a fresh install, where it does not exist at the start. Falling back to the dev-tree guess in that case
    # looked for the finished files in the wrong place, so they were never seen.
    if from_env:
        return from_env
    return str(Path.cwd() / ".." / "art" / "models")


def _active_model_override_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "visual-model-override.json"


def get_active_visual_model_override(workspace_dir: str) -> str | None:
    """A purchased Visual Mode model (visual_models_plugin.py), activated by
    name -- deliberately NOT part of persona.py's ProfileKey/character
    system. Confirmed live (2026-09-23): the purchasable catalog's own
    files have no day-parity A/B pair the way CarolineA/B and PeterA/B do
    (one file per name, e.g. Alice.xcfa) and no bio/gender/name identity
    attached at all -- it's a pure visual skin swap, independent of which
    character (Caroline/Peter/custom) is actually talking. Whatever
    persona.profile_key already is stays exactly as it was; only which
    .xcfa file renders changes."""
    try:
        return json.loads(_active_model_override_path(workspace_dir).read_text(encoding="utf-8")).get("modelName")
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def set_active_visual_model_override(workspace_dir: str, model_name: str | None) -> None:
    path = _active_model_override_path(workspace_dir)
    if model_name is None:
        path.unlink(missing_ok=True)
        return
    path.write_text(json.dumps({"modelName": model_name}, indent=2) + "\n", encoding="utf-8")


def resolve_visual_model(workspace_dir: str) -> dict | None:
    """Which .xcfa model backs Visual Mode right now, or None if unavailable --
    either the profile is "custom" (no model exists for a user-authored
    identity) or the resolved model file isn't actually present on disk.
    Day-parity (even day-of-month -> "A", odd -> "B") is resolved fresh every
    call rather than cached -- deliberately cheap to call repeatedly.

    A purchased-model override (see get_active_visual_model_override) is
    checked FIRST and, if set and its file is actually present, wins
    outright -- it's an independent visual skin, not tied to profile_key at
    all (see that function's own doc comment)."""
    override_name = get_active_visual_model_override(workspace_dir)
    if override_name:
        override_path = model_file(override_name)
        if override_path is not None:
            log_event("engine", "visual_mode_resolve_model", source="purchased", model_name=override_name, model_path=str(override_path), available=True)
            return {"source": "purchased", "variant": None, "modelPath": str(override_path)}
        # Activated but the file isn't actually on disk yet (download still
        # pending/in-flight, or failed) -- fall through to the normal
        # Caroline/Peter resolution below rather than silently going dark.
        log_event("engine", "visual_mode_resolve_model", source="purchased", model_name=override_name, available=False, reason="file_missing")

    persona = get_persona(workspace_dir)
    if persona.profile_key not in ("caroline", "peter"):
        log_event("engine", "visual_mode_resolve_model", profile_key=persona.profile_key, available=False)
        return None

    variant = "A" if datetime.now().day % 2 == 0 else "B"
    name = f"{'Caroline' if persona.profile_key == 'caroline' else 'Peter'}{variant}"
    found = model_file(name)
    if found is None:
        log_event("engine", "visual_mode_resolve_model", model_path=str(Path(models_dir()) / f"{name}{MODEL_EXT}"), available=False)
        return None
    model_path = str(found)

    log_event("engine", "visual_mode_resolve_model", source=persona.profile_key, variant=variant, model_path=model_path, available=True)
    return {"source": persona.profile_key, "variant": variant, "modelPath": model_path}


def is_visual_mode_available(workspace_dir: str) -> bool:
    return resolve_visual_model(workspace_dir) is not None


def profile_supports_visual_mode(workspace_dir: str) -> bool:
    """Whether Visual Mode could EVER apply to the current persona --
    independent of whether the model files are actually downloaded yet (see
    resolve_visual_model for that). Only "custom" has no model at all; for
    caroline/peter, a missing file just means the Settings toggle needs to
    download it first (main.py's visual_mode_set), not that it's
    unavailable."""
    return get_persona(workspace_dir).profile_key in ("caroline", "peter")


def _builtin_names_for_profile(workspace_dir: str) -> list[str]:
    profile_key = get_persona(workspace_dir).profile_key
    if profile_key == "caroline":
        return ["CarolineA", "CarolineB"]
    if profile_key == "peter":
        return ["PeterA", "PeterB"]
    return []


def missing_builtin_models(workspace_dir: str) -> list[str]:
    """Which of the current persona's two day-parity files (both needed --
    see resolve_visual_model's own A/B rotation) are not on disk yet as .fxa
    (a legacy .xcfa still works but is replaced by the download)."""
    base = Path(models_dir())
    return [name for name in _builtin_names_for_profile(workspace_dir) if not (base / f"{name}{MODEL_EXT}").exists()]


# The models and RoCat's cache of the sites share one tenth of the room the disk has for them (its free room plus what they
# hold themselves). RoCat knows both and answers (GET /models/room on its control port); outside RoCat the models alone are
# held to the same tenth. A model is fetched only when it fits; otherwise it waits for the next start (2026-12-18).
MODELS_SHARE = 10


def _remote_size(url: str) -> int:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Caroline"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return int(response.headers["Content-Length"])


def _free_bytes() -> int:
    folder = Path(models_dir()).absolute()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent   # the folder is made by the first download
    return shutil.disk_usage(folder).free


def _models_held() -> int:
    base = Path(models_dir())
    return sum(f.stat().st_size for f in base.glob("*") if f.is_file()) if base.is_dir() else 0


def _rocat_room(need: int) -> dict | None:
    """RoCat's answer {ok, free, models, cache, budget, need}, or None when this is not RoCat (or it does not answer)."""
    control, token = os.environ.get("CAROLINE_ROCAT_CONTROL"), os.environ.get("CAROLINE_ROCAT_CONTROL_TOKEN")
    if not (control and token):
        return None
    try:
        request = urllib.request.Request(f"http://{control}/models/room?need={need}", headers={"X-RoCat-Token": token})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())
    except Exception as exc:  # noqa: BLE001 -- an older RoCat has no such route: the models alone are held to the tenth
        log_event("engine", "visual_model_room_unavailable", error=str(exc)[:200])
        return None


def _space_problem(files: list[tuple[str, str]]) -> str | None:
    base = Path(models_dir())
    try:
        left = 0
        for name, url in files:
            partial = base / f"{name}{MODEL_EXT}.downloading"
            left += max(0, _remote_size(url) - (partial.stat().st_size if partial.exists() else 0))
        room = _rocat_room(left)
        if room is None:
            free, held = _free_bytes(), _models_held()
            budget = (free + held) // MODELS_SHARE
            room = {"ok": left <= free and held + left <= budget, "free": free, "models": held, "cache": 0, "budget": budget}
    except Exception as exc:
        log_event("engine", "visual_model_space_check_failed", error=str(exc))
        return "The Visual Mode model was not downloaded: its size could not be checked."
    if room.get("ok"):
        return None
    gb = 1_000_000_000
    return (f"Visual Mode models were not downloaded: with {left / gb:.1f} GB more they and the cache of the sites would take "
            f"{(room['models'] + room['cache'] + left) / gb:.1f} GB, and no more than a tenth of the disk room "
            f"({room['budget'] / gb:.1f} GB) is given to them; {room['free'] / gb:.0f} GB is free.")


async def space_problem(files: list[tuple[str, str]]) -> str | None:
    """Why the files (name, url) must not be downloaded now, or None when there is room."""
    problem = await asyncio.to_thread(_space_problem, files)
    if problem:
        log_event("engine", "visual_model_download_refused", models=[name for name, _ in files], reason=problem)
    return problem


async def builtin_space_problem(names: list[str]) -> str | None:
    return await space_problem([(name, f"{BUILTIN_MODELS_BASE_URL}/{name}{MODEL_EXT}") for name in names])


def download_refused_message(problem: str) -> dict:
    return {"type": "visual_model_download_refused", "message": problem}


def builtin_download_message(name: str) -> dict:
    """The host message that starts the download of one built-in model (the host's downloader resumes a partial file and
    checks the sha256)."""
    return {
        "type": "visual_model_download_start",
        "modelName": name,
        "url": f"{BUILTIN_MODELS_BASE_URL}/{name}{MODEL_EXT}",
        "shaUrl": f"{BUILTIN_MODELS_BASE_URL}/{name}{MODEL_EXT}.sha256",
    }


class BackgroundDownloads:
    """The two models of the character selected now (A and B) come to the machine on their own, one after the other,
    whether or not Visual Mode is turned on; the other character's are not fetched until it is selected. Started at every
    start of the backend (once per process, at the moment the first window connects) and when the character changes; each
    finished file starts the next. A failed file stops the chain (no network, no disk space): the next start of Caroline
    tries again from where the partial file ended. Files the Settings toggle already started are not started twice.
    The caller checks the disk room (builtin_space_problem) before sending each download."""

    def __init__(self) -> None:
        self.queue: list[str] = []
        self.current: str | None = None
        self.skip: set[str] = set()   # being fetched by the toggle (or a flushed pending download) in this process

    def begin(self, workspace_dir: str, already_started: set[str]) -> str | None:
        self.skip = set(already_started)
        self.queue = [n for n in missing_builtin_models(workspace_dir) if n not in self.skip]
        self.current = None
        return self._next()

    def retarget(self, workspace_dir: str) -> str | None:
        """The character changed. The name to start now, or None (nothing missing, or a download is under way: the new
        character's files follow it)."""
        self.queue = [n for n in missing_builtin_models(workspace_dir) if n not in self.skip and n != self.current]
        return None if self.current else self._next()

    def stop(self) -> None:
        self.queue.clear()
        self.current = None

    def _next(self) -> str | None:
        self.current = self.queue.pop(0) if self.queue else None
        return self.current

    def done(self, name: str, ok: bool) -> str | None:
        """A model finished (or failed). The name of the next one to start, or None."""
        if name != self.current:
            return None   # not ours: a purchased model, or one the toggle started
        if not ok:
            self.stop()
            return None
        return self._next()

    def taken_over(self, name: str) -> None:
        """The Settings toggle asks for this one right now: it is fetched on its own, not twice."""
        self.skip.add(name)
        if name in self.queue:
            self.queue.remove(name)


background_downloads = BackgroundDownloads()


def _pending_builtin_downloads_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "visual-mode-pending-builtin-downloads.json"


def load_pending_builtin_downloads(workspace_dir: str) -> list[str]:
    try:
        return json.loads(_pending_builtin_downloads_path(workspace_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save_pending_builtin_downloads(workspace_dir: str, names: list[str]) -> None:
    _pending_builtin_downloads_path(workspace_dir).write_text(json.dumps(names, indent=2) + "\n", encoding="utf-8")


def add_pending_builtin_download(workspace_dir: str, name: str) -> None:
    pending = load_pending_builtin_downloads(workspace_dir)
    if name not in pending:
        pending.append(name)
        _save_pending_builtin_downloads(workspace_dir, pending)


def remove_pending_builtin_download(workspace_dir: str, name: str) -> None:
    pending = load_pending_builtin_downloads(workspace_dir)
    if name in pending:
        pending.remove(name)
        _save_pending_builtin_downloads(workspace_dir, pending)


async def trigger_builtin_download_now(name: str) -> bool:
    """Best-effort immediate trigger over this turn's own WS connection, same
    shape/caveats as visual_models_plugin.py's own _try_trigger_download_now
    (never raises -- a headless session with no real websocket just means
    the caller's own pending-list + main.py's startup flush deliver it
    later)."""
    try:
        send = get_send()
        await send({
            "type": "visual_model_download_start",
            "modelName": name,
            "url": f"{BUILTIN_MODELS_BASE_URL}/{name}{MODEL_EXT}",
            "shaUrl": f"{BUILTIN_MODELS_BASE_URL}/{name}{MODEL_EXT}.sha256",
        })
        log_event("engine", "visual_model_builtin_download_triggered", model_name=name)
        return True
    except Exception as exc:
        log_event("engine", "visual_model_builtin_download_trigger_failed", model_name=name, error=str(exc))
        return False
