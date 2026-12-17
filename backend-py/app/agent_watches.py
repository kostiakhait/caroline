"""Watches of standing agents (stage C5): a source an agent waits on, polled by code with no model turn, so the agent
wakes only when something changed (standing_agents._poll_watches queues the wake).

Kinds -- the source, and what "changed" means:
  url     a page: the digest of its text (whitespace folded)
  file    one file: size and modification time
  folder  a folder tree: names, sizes and modification times
  git     a repository, local path or URL: the commit the branch (default HEAD) is at
  mail    a mailbox (the address, with its saved credentials; extra.query narrows it): the highest message uid

Nothing secret is kept in a watch: a mailbox's password is filled in again from Caroline's saved credentials at
every poll (as the reply watch does)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from app.logging_setup import log_event

KINDS = ("url", "file", "folder", "git", "mail")
URL_MAX_BYTES = 2_000_000
FOLDER_MAX_ENTRIES = 20000
POLL_TIMEOUT_S = 30


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:24]


async def _digest_url(target: str, extra: dict[str, Any]) -> str:
    import httpx
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        async with client.stream("GET", target, headers={"User-Agent": "Caroline-watch"}) as response:
            response.raise_for_status()
            body = b""
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > URL_MAX_BYTES:
                    break
    return _sha(re.sub(r"\s+", " ", body.decode("utf-8", "replace")))


def _digest_file(target: str, extra: dict[str, Any]) -> str:
    st = os.stat(target)
    return f"{st.st_size}:{st.st_mtime_ns}"


def _digest_folder(target: str, extra: dict[str, Any]) -> str:
    root = Path(target)
    rows: list[str] = []
    for current, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            path = Path(current) / name
            try:
                st = path.stat()
            except OSError:
                continue
            rows.append(f"{path.relative_to(root).as_posix()}|{st.st_size}|{st.st_mtime_ns}")
            if len(rows) >= FOLDER_MAX_ENTRIES:
                return _sha("\n".join(rows))
    return _sha("\n".join(rows))


async def _digest_git(target: str, extra: dict[str, Any]) -> str:
    ref = str(extra.get("ref") or "HEAD")
    if re.match(r"^[a-z]+://|^git@", target):
        args = ["git", "ls-remote", target, ref]
    else:
        args = ["git", "-C", target, "rev-parse", ref]
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), POLL_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        raise
    if proc.returncode != 0:
        raise RuntimeError(err.decode("utf-8", "replace").strip()[:200] or f"git exit {proc.returncode}")
    return out.decode("utf-8", "replace").split()[0] if out.strip() else ""


async def _digest_mail(target: str, extra: dict[str, Any]) -> str:
    from app.plugins import email_credentials
    from app.plugins.email_plugin import email_latest_uid
    creds = await email_credentials.fill({"address": target})
    uid = await email_latest_uid(creds["address"], creds["password"], creds.get("imapHost"), query=extra.get("query") or None,
                                 creds=creds)
    return str(uid)


async def digest(kind: str, target: str, extra: dict[str, Any]) -> str:
    if kind == "url":
        return await _digest_url(target, extra)
    if kind == "file":
        return await asyncio.to_thread(_digest_file, target, extra)
    if kind == "folder":
        return await asyncio.to_thread(_digest_folder, target, extra)
    if kind == "git":
        return await _digest_git(target, extra)
    if kind == "mail":
        return await _digest_mail(target, extra)
    raise ValueError(f"unknown watch kind {kind}")


async def check(watch: dict[str, Any]) -> tuple[bool, str | None, str]:
    """(changed, new digest or None when the poll failed, a line saying what changed). The first poll only sets
    the baseline (the caller treats a missing lastDigest as no change)."""
    try:
        now = await asyncio.wait_for(digest(watch["kind"], watch["target"], watch.get("extra") or {}), POLL_TIMEOUT_S + 10)
    except Exception as exc:  # noqa: BLE001 -- a failed poll is a missed look, not a change
        log_event("engine", "agent_watch_poll_failed", kind=watch.get("kind"), target=watch.get("target"), error=str(exc)[:200], error_type=type(exc).__name__)
        return False, None, f"poll failed: {exc}"
    before = watch.get("lastDigest")
    changed = before is not None and now != before
    return changed, now, f"{watch['kind']} {watch['target']}: was {before}, now {now}" if changed else ""
