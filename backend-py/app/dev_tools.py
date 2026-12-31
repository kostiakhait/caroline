"""Blender and Unreal Engine on the user's computer: finding what is there, and fetching Blender when it is needed.

Blender is one pinned release (the Ferret pipeline's), downloaded from blender.org against its sha256 into
Caroline's own tools folder. Unreal Engine is only looked for here: installing it needs the user's Epic account, so it
is ordinary work Caroline does with them (skills-src/unreal-engine)."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Callable

import httpx

from app.workspace_dir import WORKSPACE_DIR

BLENDER_VERSION = "4.2.3"
_BASE = "https://download.blender.org/release/Blender4.2/"
# platform -> (file, sha256 from blender-4.2.3.sha256, size in MB for the progress text)
_BUILDS = {
    ("win32", "x64"): ("blender-4.2.3-windows-x64.zip", "7f8be9b1dc904e7689b3112659791c29cc9ed9d46ce57c4ea5b31a0621489b3a"),
    ("linux", "x64"): ("blender-4.2.3-linux-x64.tar.xz", "3a64efd1982465395abab4259b4091d5c8c56054c7267e9633e4f702a71ea3f4"),
    ("darwin", "arm64"): ("blender-4.2.3-macos-arm64.dmg", "cb12963b9d9977f2c71a4b5c2b51ae65cb031484213672f2ddcf743cc72213b5"),
    ("darwin", "x64"): ("blender-4.2.3-macos-x64.dmg", "c5dd47da2e620633f20e700aa6ee0fa65f53e810a68bee1eda27510b71c701d7"),
}


def tools_dir() -> Path:
    return Path(WORKSPACE_DIR).parent / "tools"


def _arch() -> str:
    return "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"


def _version_key(path: Path) -> list[int]:
    digits = "".join(c if c.isdigit() else " " for c in str(path))
    return [int(n) for n in digits.split()]


def export_ferret_tool_env() -> dict[str, str]:
    """The Ferret command line's Blender and Python jobs (ferret aircraft) in her own processes: FERRET_PYTHON is her interpreter (it has
    numpy and Pillow), FERRET_BLENDER the Blender found on the computer (CAROLINE_BLENDER first: RoCat's); what is set already stays."""
    done: dict[str, str] = {}
    if not os.environ.get("FERRET_PYTHON"):
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():   # a console interpreter: its output is read
            exe = exe.with_name("python.exe")
        os.environ["FERRET_PYTHON"] = done["FERRET_PYTHON"] = str(exe)
    if not os.environ.get("FERRET_BLENDER"):
        found = find_blender()
        if found:
            os.environ["FERRET_BLENDER"] = done["FERRET_BLENDER"] = found
    return done


def find_blender() -> str | None:
    """CAROLINE_BLENDER, Caroline's own copy, then the computer's installs (newest first), then PATH."""
    given = os.environ.get("CAROLINE_BLENDER")
    if given and Path(given).is_file():
        return given
    exe = "blender.exe" if sys.platform == "win32" else "blender"
    inner = "Blender.app/Contents/MacOS/Blender" if sys.platform == "darwin" else exe
    own = tools_dir() / f"blender-{BLENDER_VERSION}" / inner
    if own.is_file():
        return str(own)
    found: list[Path] = []
    if sys.platform == "win32":
        for var in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(var)
            if base:
                found += Path(base, "Blender Foundation").glob("*/blender.exe")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            found += Path(local, "Programs").glob("*lender*/blender.exe")
        found += _windows_other_blenders()
    elif sys.platform == "darwin":
        for base in (Path("/Applications"), Path.home() / "Applications"):
            found += base.glob("Blender*.app/Contents/MacOS/Blender")
    else:
        found += Path("/opt").glob("blender*/blender")
    if found:
        return str(max(found, key=_version_key))
    return shutil.which("blender")


def _windows_other_blenders() -> list[Path]:
    """A portable or hand-placed Blender: what .blend files open with, and folders named after it near a drive's root."""
    import winreg

    found: list[Path] = []
    try:
        command = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, r"blendfile\shell\open\command")
        exe = Path(command.split('"')[1].replace("blender-launcher.exe", "blender.exe"))
        if exe.is_file():
            found.append(exe)
    except (OSError, IndexError):
        pass
    for drive in "CDEFGH":
        for pattern in ("*lender*/blender.exe", "*lender*/*lender*/blender.exe", "*/*lender*/blender.exe"):
            try:
                found += Path(f"{drive}:\\").glob(pattern)
            except OSError:
                pass
    return found


def install_blender(progress: Callable[[str], None]) -> str:
    """Downloads and unpacks the pinned Blender (blocking); returns the executable."""
    key = (sys.platform if sys.platform in ("win32", "darwin") else "linux", _arch())
    if key not in _BUILDS:
        raise RuntimeError(f"blender.org has no Blender {BLENDER_VERSION} for {key[0]} {key[1]}")
    name, expected = _BUILDS[key]
    root = tools_dir()
    root.mkdir(parents=True, exist_ok=True)
    archive = root / (name + ".download")
    target = root / f"blender-{BLENDER_VERSION}"
    staging = root / f"blender-{BLENDER_VERSION}.new"
    try:
        digest = hashlib.sha256()
        with httpx.stream("GET", _BASE + name, follow_redirects=True, timeout=120.0) as resp:
            resp.raise_for_status()
            total, got, shown = int(resp.headers.get("content-length") or 0), 0, -10
            with archive.open("wb") as out:
                for chunk in resp.iter_bytes(1 << 20):
                    out.write(chunk)
                    digest.update(chunk)
                    got += len(chunk)
                    percent = 100 * got // total if total else 0
                    if percent >= shown + 10:
                        shown = percent
                        progress(f"downloading Blender {BLENDER_VERSION}: {percent}% of {total >> 20} MB")
        if digest.hexdigest() != expected:
            raise RuntimeError(f"{name}: wrong sha256, the download is not used")
        progress("unpacking Blender")
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir()
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                z.extractall(staging)
        elif name.endswith(".tar.xz"):
            with tarfile.open(archive, "r:xz") as t:
                t.extractall(staging, filter="tar")
        else:
            mount = staging / ".mount"
            mount.mkdir()
            subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount), str(archive)],
                           check=True, capture_output=True)
            try:
                subprocess.run(["ditto", str(mount / "Blender.app"), str(staging / "Blender.app")], check=True)
            finally:
                subprocess.run(["hdiutil", "detach", str(mount)], capture_output=True)
            mount.rmdir()
        # the zip and tar hold one top folder; the dmg gave Blender.app itself
        entries = list(staging.iterdir())
        source = entries[0] if len(entries) == 1 and entries[0].name.startswith("blender-") else staging
        shutil.rmtree(target, ignore_errors=True)
        source.rename(target)
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
    exe = find_blender()
    if exe is None:
        raise RuntimeError(f"the archive {name} has no Blender executable")
    return exe


def _engine_at(folder: Path) -> dict[str, str] | None:
    sub = {"win32": "Win64/UnrealEditor-Cmd.exe", "darwin": "Mac/UnrealEditor-Cmd"}.get(sys.platform, "Linux/UnrealEditor-Cmd")
    cmd = folder / "Engine" / "Binaries" / sub
    try:
        build = json.loads((folder / "Engine" / "Build" / "Build.version").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not cmd.is_file():
        return None
    return {"version": f"{build.get('MajorVersion')}.{build.get('MinorVersion')}.{build.get('PatchVersion', 0)}",
            "dir": str(folder), "editorCmd": str(cmd)}


def find_unreal() -> list[dict[str, str]]:
    """Every Unreal Engine here, newest first: the Epic launcher's list, the registry, the usual folders."""
    folders: set[Path] = set()
    if os.environ.get("CAROLINE_UE_ROOT"):
        folders.add(Path(os.environ["CAROLINE_UE_ROOT"]))
    if sys.platform == "win32":
        launcher = Path(os.environ.get("ProgramData", r"C:\ProgramData"), "Epic", "UnrealEngineLauncher", "LauncherInstalled.dat")
        folders |= _windows_registry_engines()
        parents = [Path(f"{d}:\\", *p) for d in "CDEFGH" for p in (("Program Files", "Epic Games"), ("Epic Games",), ())]
    elif sys.platform == "darwin":
        launcher = Path.home() / "Library/Application Support/Epic/UnrealEngineLauncher/LauncherInstalled.dat"
        parents = [Path("/Users/Shared/Epic Games")]
    else:
        launcher = Path.home() / ".config/Epic/UnrealEngineLauncher/LauncherInstalled.dat"
        parents = [Path.home(), Path.home() / "UnrealEngine", Path("/opt")]
    try:
        for item in json.loads(launcher.read_text(encoding="utf-8-sig")).get("InstallationList", []):
            if str(item.get("AppName", "")).startswith("UE_"):
                folders.add(Path(item["InstallLocation"]))
    except (OSError, ValueError, KeyError):
        pass
    for parent in parents:
        for pattern in ("UE_[0-9]*", "Linux_Unreal_Engine_*", "UnrealEngine*"):
            try:
                folders |= set(parent.glob(pattern))
            except OSError:
                pass
    engines = {e["editorCmd"].lower(): e for e in (_engine_at(f) for f in folders) if e}
    return sorted(engines.values(), key=lambda e: _version_key(Path(e["version"])), reverse=True)


def _windows_registry_engines() -> set[Path]:
    import winreg

    found: set[Path] = set()

    def values(key) -> None:
        index = 0
        while True:
            try:
                name, value, _ = winreg.EnumValue(key, index)
            except OSError:
                return
            if isinstance(value, str) and (name == "InstalledDirectory" or "Builds" in str(name) or ":" in value):
                found.add(Path(value))
            index += 1

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine") as key:
            index = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, index)
                except OSError:
                    break
                with winreg.OpenKey(key, sub) as child:
                    values(child)
                index += 1
    except OSError:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds") as key:
            values(key)
    except OSError:
        pass
    return found
