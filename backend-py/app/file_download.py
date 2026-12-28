"""file_download: a file Caroline gives the person, downloaded straight from the chat (2026-11-24).

Per explicit instruction: when Caroline hands over a file, the chat must carry a link to download it. chat.js renders
every [name](file:///path) link with a download button; the click asks for the bytes with the control op
file_download over the tab's own WebSocket -- the one channel every host has (the Ferret editor reaches her backend
only through it) -- in chunks, so a big file never makes one huge frame.

A link's path comes from Markdown: `file:///C:/x/y.docx` on Windows, but `file:///var/lib/x.fex` on Linux arrives as
`var/lib/x.fex` (the third slash is the link's own); a relative path is taken in her workspace."""

from __future__ import annotations

import base64
import mimetypes
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

CHUNK_BYTES = 4 * 1024 * 1024


def _spellings(raw: str) -> list[str]:
    """The ways a link's text may name one path: as written, slashes made alike (a link comes with `\\`, `/` or both,
    on any OS), and percent-decoded (a path that went through a URL once or twice) -- 2026-12-28, a folder link
    `...path=D%3A%2Ftemp%2F...` was refused although the folder exists."""
    text = (raw or "").strip().strip("\"'<>").strip()
    out: list[str] = []

    def add(t: str) -> None:
        t = t.strip()
        if t and t not in out:
            out.append(t)

    bases = [text]
    for _ in range(2):
        decoded = unquote(bases[-1])
        if decoded == bases[-1]:
            break
        bases.append(decoded)
    for base in bases:
        t = base
        if re.match(r"^file:[/\\]{2,}", t, re.IGNORECASE):
            t = re.sub(r"^file:[/\\]{2,}(?:localhost[/\\])?", "", t, flags=re.IGNORECASE)
            if not re.match(r"^[A-Za-z]:", t):
                t = "/" + t if not t.startswith(("/", "\\")) else t   # file:///var/x on Linux arrives as var/x
        if len(t) > 2 and t[0] in "/\\" and t[2] == ":":
            t = t[1:]                                         # /D:/... -> D:/...
        if t.startswith("~"):
            t = str(Path(t).expanduser())
        add(t)
        if "\\" in t and not t.startswith("\\\\"):
            add(t.replace("\\", "/"))
        if "/" in t and os.name == "nt":
            add(t.replace("/", "\\"))
        if len(t) > 3 and t[-1] in "/\\":
            add(t.rstrip("/\\"))
    return out


def resolve_path(raw: str, workspace_dir: str, allow_dir: bool = False) -> Path | None:
    """The existing file (with allow_dir: file or folder) a chat link names, or None."""
    for text in _spellings(raw):
        candidates = [Path(text)]
        if not Path(text).is_absolute():
            candidates += [Path("/" + text), Path(workspace_dir) / text]
        for c in candidates:
            try:
                if c.is_file() or (allow_dir and c.is_dir()):
                    return c
            except OSError:
                continue
    return None


def list_folder_html(folder: Path, port_base: str) -> str:
    """A folder as a page: its files and subfolders, each a link that opens (a file downloads, a folder lists)."""
    from html import escape
    from urllib.parse import quote

    def href(p: Path, download: bool) -> str:
        return f"{port_base}/api/local-file?{'download=1&' if download else ''}path={quote(str(p), safe='')}"

    try:
        items = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as exc:
        return f"<!doctype html><meta charset=utf-8><p>Cannot read {escape(str(folder))}: {escape(str(exc))}</p>"
    rows = []
    if folder.parent != folder:
        rows.append(f'<li><a href="{escape(href(folder.parent, False))}">..</a></li>')
    for p in items:
        try:
            is_dir = p.is_dir()
            size = "" if is_dir else f" <small>{p.stat().st_size:,} B</small>"
        except OSError:
            is_dir, size = False, ""
        label = escape(p.name) + ("/" if is_dir else "")
        rows.append(f'<li><a href="{escape(href(p, not is_dir))}">{label}</a>{size}</li>')
    return ("<!doctype html><meta charset=utf-8><title>" + escape(folder.name or str(folder)) + "</title>"
            "<body style='font-family:sans-serif'><h3>" + escape(str(folder)) + "</h3><ul>" + "".join(rows) + "</ul></body>")


def read_chunk(path: Path, offset: int) -> dict[str, Any]:
    size = path.stat().st_size
    offset = max(0, min(int(offset or 0), size))
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(CHUNK_BYTES)
    return {
        "name": path.name,
        "size": size,
        "offset": offset,
        "mimeType": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        "dataBase64": base64.b64encode(data).decode("ascii"),
        "done": offset + len(data) >= size,
    }
