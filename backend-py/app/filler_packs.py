"""The filler remarks' talking-head clips, rendered once per model (tools/build_filler_clips.py) and fetched from the
download server instead of being rendered on every machine (docs/CONTINUOUS_NARRATION_PLAN.md 7d).

A pack is a flat tar of clips named by the renderer's own cache keys. It is unpacked into the clip cache the host of this
platform reads, so a filler is then a cache hit with nothing rendered. The same code serves Windows, Linux and macOS; they
differ only in the folder and, on macOS, in the clip container (.mov, hence a pack of its own). The cache lives in the
temp folder, which the system may clean: what is installed is checked file by file at every start."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from app.filler_phrases import SHIPPED_DIR
from app.logging_setup import log_event
from app.update_service import detect_platform
from app.visual_mode import BUILTIN_MODEL_NAMES, BUILTIN_MODELS_BASE_URL, MODEL_EXT, models_dir

# What a pack may hold: the renderer's cache names and nothing else.
_MEMBER = re.compile(r"(rest-)?[0-9a-f]{40}\.(webm|mov|png)")

_lock = asyncio.Lock()


def clip_cache_dir(platform: str) -> Path | None:
    """The folder the host's renderer looks in; None where there is no clip cache (OS Beroun draws the face itself)."""
    if platform == "windows":
        return Path(tempfile.gettempdir()) / "CarolineVisualModeClips"     # Windows/Caroline/VisualModeManager.cs
    if platform == "beroun":
        return None
    return Path(os.environ.get("XCFA_CLIP_CACHE") or Path(tempfile.gettempdir()) / "xcfa-clip-cache")   # XcfaBridge


def pack_name(model: str, platform: str) -> str:
    return f"{model}-clips-mac.tar" if platform.startswith("macos") else f"{model}-clips.tar"


def _fillers_fingerprint() -> str:
    """Changes when the shipped filler audio does: the clips are keyed by the audio, so the pack must be fetched again."""
    listing = sorted((p.relative_to(SHIPPED_DIR).as_posix(), p.stat().st_size) for p in SHIPPED_DIR.rglob("*.mp3"))
    return hashlib.sha1(json.dumps(listing).encode()).hexdigest()[:12]


def _marker(cache: Path, model: str, model_size: int) -> Path:
    return cache / f"{model}-{model_size}-{_fillers_fingerprint()}.pack"


def _is_installed(marker: Path) -> bool:
    try:
        names = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(names) and all((marker.parent / n).exists() for n in names)


def _fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Caroline"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def _install(model: str, model_size: int, cache: Path, platform: str) -> int:
    """Downloads, verifies and unpacks one model's pack. The number of files, 0 when it was there already."""
    marker = _marker(cache, model, model_size)
    if _is_installed(marker):
        return 0
    url = f"{BUILTIN_MODELS_BASE_URL}/{pack_name(model, platform)}"
    expected = _fetch(f"{url}.sha256").decode("ascii", "replace").strip()[:64].lower()
    data = _fetch(url)
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise ValueError(f"hash mismatch: expected {expected}, got {actual}")
    cache.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for member in tar:
            if not member.isfile() or not _MEMBER.fullmatch(member.name):
                continue
            partial = cache / f"{member.name}.tmp"
            partial.write_bytes(tar.extractfile(member).read())
            partial.replace(cache / member.name)
            names.append(member.name)
    marker.write_text(json.dumps(names), encoding="utf-8")
    return len(names)


async def ensure_filler_packs(platform: str | None = None) -> None:
    """Brings the packs of every built-in model that is on disk. A failure (offline, no pack published) is logged and
    tried again at the next call; the fillers are then rendered on this machine as before."""
    platform = platform or detect_platform()
    cache = clip_cache_dir(platform)
    if cache is None:
        return
    async with _lock:
        for model in sorted(BUILTIN_MODEL_NAMES):
            try:
                model_size = (Path(models_dir()) / f"{model}{MODEL_EXT}").stat().st_size
            except OSError:
                continue
            try:
                count = await asyncio.to_thread(_install, model, model_size, cache, platform)
            except Exception as exc:
                log_event("engine", "filler_pack_failed", model_name=model, error=str(exc))
                continue
            if count:
                log_event("engine", "filler_pack_installed", model_name=model, files=count)
