"""Her visual mode as a service of the backend (RoCat, owner's decision 48): the talking-head clips are made here, the browser only plays them.

The renderer is the C# XcfaBridge (vendor/XcfaRenderer/Bridge) run as a child process and spoken to over a pipe, one JSON object per line -- the
same protocol the Linux shell uses (linux-shell/visual_bridge.py). The host gives its path: CAROLINE_XCFA_BRIDGE is XcfaBridge.exe (a
self-contained publish, `dotnet publish -r win-x64 --self-contained`; on the Mac the osx build) or XcfaBridge.dll (run with `dotnet`).
ffmpeg is CAROLINE_FFMPEG_PATH. Clips are always asked as VP9 + alpha .webm (what the browser plays), on every platform.

Routes (main.py, on her own port, behind the same Origin/Host check): POST /api/visual/config, POST /api/visual/render, GET /api/visual/clip/<id>.webm,
GET /api/visual/rest.png, POST /api/visual/model_download, GET /api/visual/model_download?name=. No fastapi in this module."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from app.logging_setup import log_event

BRIDGE_ENV = "CAROLINE_XCFA_BRIDGE"
FFMPEG_ENV = "CAROLINE_FFMPEG_PATH"
READY_WAIT_S = 90.0
RENDER_WAIT_S = 300.0
CLIP_KEEP_S = 3600
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def bridge_command() -> list[str] | None:
    path = os.environ.get(BRIDGE_ENV)
    if not path or not Path(path).exists():
        return None
    return ["dotnet", path] if path.lower().endswith(".dll") else [path]


def _work_dir() -> Path:
    from app.workspace_dir import WORKSPACE_DIR

    folder = Path(WORKSPACE_DIR) / "visual"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class VisualService:
    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._ready = asyncio.Event()
        self._rest: str | None = None
        self._model: str | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._write_lock = asyncio.Lock()
        self._downloads: dict[str, dict[str, Any]] = {}

    # -- the bridge ---------------------------------------------------------------------------------------------------------
    async def configure(self, model_path: str | None) -> dict[str, Any]:
        if not model_path:
            return {"ok": False, "error": "no model (visual mode is off)"}
        command = bridge_command()
        if command is None:
            return {"ok": False, "error": f"{BRIDGE_ENV} is not set or does not exist: visual mode stays off"}
        if not Path(model_path).is_file():
            return {"ok": False, "error": f"model file not found: {model_path}"}
        if self._proc is None or self._proc.returncode is not None:
            self._ready.clear()
            env = dict(os.environ)
            env.setdefault("XCFA_CLIP_CACHE", str(_work_dir() / "cache"))
            # The backend runs under pythonw: a console program started from it would get a console window of its own.
            flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            self._proc = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env, **flags)
            asyncio.create_task(self._read_events(self._proc))
        elif self._model == model_path and self._ready.is_set():
            return {"ok": True, "ready": True}
        else:
            self._ready.clear()
        self._model = model_path
        await self._send({"cmd": "configure", "modelPath": model_path, "ffmpeg": os.environ.get(FFMPEG_ENV) or "ffmpeg", "height": 480})
        log_event("engine", "visual_warming", model=model_path)
        return {"ok": True, "ready": False}

    async def _send(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        async with self._write_lock:
            proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            await proc.stdin.drain()

    async def _read_events(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            try:
                event = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            kind = event.get("event")
            if kind == "ready":
                self._rest = event.get("rest")
                self._ready.set()
                log_event("engine", "visual_ready", prep_ms=event.get("prepMs"))
            elif kind in ("rendered", "cancelled"):
                future = self._pending.pop(str(event.get("id")), None)
                if future is not None and not future.done():
                    future.set_result(event)
            elif kind == "error":
                log_event("engine", "visual_bridge_error", message=str(event.get("message"))[:300])
        for future in self._pending.values():          # the bridge ended: nobody waits for it any more
            if not future.done():
                future.set_result({"ok": False, "error": "the renderer stopped"})
        self._pending.clear()
        if self._proc is proc:
            self._proc = None
            self._ready.clear()

    async def render(self, request_id: str, audio_b64: str) -> dict[str, Any]:
        try:
            await asyncio.wait_for(self._ready.wait(), READY_WAIT_S)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "the model is not warm"}
        import base64

        safe = _SAFE.sub("_", request_id)[:80] or uuid.uuid4().hex
        folder = _work_dir() / "clips"
        folder.mkdir(parents=True, exist_ok=True)
        self._sweep(folder)
        audio, out = folder / f"{safe}.mp3", folder / f"{safe}.webm"
        audio.write_bytes(base64.b64decode(audio_b64))
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[safe] = future
        await self._send({"cmd": "render", "id": safe, "audio": str(audio), "out": str(out)})
        try:
            event = await asyncio.wait_for(future, RENDER_WAIT_S)
        except asyncio.TimeoutError:
            self._pending.pop(safe, None)
            return {"ok": False, "error": "render timed out"}
        finally:
            audio.unlink(missing_ok=True)
        if not event.get("ok") or not out.is_file():
            return {"ok": False, "error": event.get("error") or "render failed"}
        return {"ok": True, "clipUrl": f"/api/visual/clip/{safe}.webm", "durationS": event.get("durationS"), "cached": bool(event.get("cached"))}

    @staticmethod
    def _sweep(folder: Path) -> None:
        cutoff = time.time() - CLIP_KEEP_S
        for f in folder.iterdir():
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass

    def clip_path(self, name: str) -> Path | None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.webm", name or "") or ".." in name:
            return None
        path = _work_dir() / "clips" / name
        return path if path.is_file() else None

    def rest_path(self) -> Path | None:
        return Path(self._rest) if self._rest and Path(self._rest).is_file() else None

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            try:
                await self._send({"cmd": "quit"})
                await asyncio.wait_for(proc.wait(), 5)
            except Exception:  # noqa: BLE001
                proc.kill()

    # -- the model download (what VisualModelDownloader.cs does on Windows) -------------------------------------------------------
    def download_status(self, name: str) -> dict[str, Any]:
        return dict(self._downloads.get(name) or {"percent": 0, "done": False, "ok": False, "error": "no such download"})

    async def start_download(self, model_name: str, url: str, sha_url: str | None) -> dict[str, Any]:
        name = _SAFE.sub("_", model_name or "")
        if not name or not url:
            return {"ok": False, "error": "modelName and url are required"}
        state = self._downloads.get(name)
        if state is not None and not state["done"]:
            return {"ok": True, "started": False}
        self._downloads[name] = {"percent": 0, "done": False, "ok": False, "error": None}
        asyncio.create_task(self._download(name, url, sha_url))
        return {"ok": True, "started": True}

    async def _download(self, name: str, url: str, sha_url: str | None) -> None:
        import httpx
        from app.visual_mode import models_dir

        state = self._downloads[name]
        dest = Path(models_dir()) / f"{name}.fxa"
        temp = Path(str(dest) + ".downloading")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            expected = None
            if sha_url:
                async with httpx.AsyncClient(timeout=60) as client:
                    body = (await client.get(sha_url)).text.strip()
                if re.fullmatch(r"[0-9a-fA-F]{64}", body[:64]):
                    expected = body[:64].lower()
            last_error: Exception | None = None
            for attempt in range(1, 6):
                try:
                    await self._download_once(url, temp, state)
                    last_error = None
                    break
                except (httpx.HTTPError, OSError) as exc:
                    last_error = exc
                    await asyncio.sleep(min(2 ** attempt, 15))
            if last_error is not None:
                raise last_error
            if expected is not None:
                digest = await asyncio.to_thread(_sha256, temp)
                if digest != expected:
                    temp.unlink(missing_ok=True)
                    raise ValueError(f"hash mismatch: expected {expected}, got {digest}")
            os.replace(temp, dest)
            Path(models_dir(), f"{name}.xcfa").unlink(missing_ok=True)       # the legacy file, once the new one is verified
            state.update(percent=100, done=True, ok=True, error=None)
        except Exception as exc:  # noqa: BLE001
            log_event("engine", "visual_model_download_failed", model=name, error=str(exc)[:300])
            state.update(done=True, ok=False, error=str(exc))

    @staticmethod
    async def _download_once(url: str, temp: Path, state: dict[str, Any]) -> None:
        import httpx

        have = temp.stat().st_size if temp.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=30)) as client:
            async with client.stream("GET", url, headers=headers) as response:
                resumed = have > 0 and response.status_code == 206
                if have and not resumed:
                    have = 0
                response.raise_for_status()
                total = int(response.headers.get("content-length") or 0) + (have if resumed else 0)
                done = have
                with open(temp, "ab" if resumed else "wb") as f:
                    async for chunk in response.aiter_bytes(81920):
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            state["percent"] = min(99, int(done * 100 / total))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


service = VisualService()
