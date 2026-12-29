"""files -- ports backend/src/files.ts's open_file tool: opens a local file
in the user's default Windows application, exactly like double-clicking it
in File Explorer. Also exposes generic read_file/write_file (2026-09-13):
the small-model primary path (small_model_engine.py) only ever sees tools
collected here via discover_plugins() -- unlike the full Claude Agent SDK
path, it has no built-in Read/Write/Edit of its own, so without these two
tools it has literally no way to create or read an arbitrary file. Confirmed
live as a real capability gap (2026-09-13): asked to produce a .docx, the
small model correctly reported it had no generic file-write tool at all and
just told the user to paste the text into Word themselves instead of
escalating."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.context_cap import LIST_MAX_COUNT, cap_count
from app.plugins.loader import Plugin, PluginTool
from app.session_context import get_send, get_tab_id

_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

# A NUL byte in the first BINARY_SNIFF_BYTES and no UTF-16 byte-order mark: not text. Such a file used to come
# back as up to 200,000 characters of decoding garbage -- tens of thousands of tokens of nothing (2026-11-22).
BINARY_SNIFF_BYTES = 8192


def _decode_for_reading(data: bytes) -> str | None:
    """The file's text, or None for a binary file."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\x00" in data[:BINARY_SNIFF_BYTES]:
        return None
    return data.decode("utf-8-sig", errors="replace")

# Matches the Read tool's own read cap (roughly) so a huge log/data file
# doesn't blow up the model's context in one call -- truncated rather than
# refused, since a partial read is still useful and the model can always
# ask for a further range.
MAX_READ_BYTES = 200_000


def open_file_with_default_app(path: str) -> None:
    # Linux port (2026-10-05): os.startfile doesn't exist on non-Windows at all
    # (would raise AttributeError) -- xdg-open is the de facto standard
    # "open with whatever the desktop considers the default app" on Linux,
    # same effective behavior as os.startfile.
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


async def open_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    path = args["path"]
    if not Path(path).exists():
        return {"text": f"No such file: {path}", "is_error": True}
    from app.plugins import viewer_plugin

    if viewer_plugin.is_office_document(path) and not args.get("system_app"):
        try:
            await viewer_plugin.open_office_document(path, get_send(), get_tab_id(), "opened for the person")
        except viewer_plugin.OfficeEditorError as exc:
            return {"text": f"Could not open {path} in OnlyOffice: {exc}", "is_error": True}
        return {"text": f"Opened {path} in the OnlyOffice editor."}
    open_file_with_default_app(path)
    return {"text": f"Opened {path} in its default application."}


def _office_as_text(p: Path) -> str | None:
    """A Word / Excel / PowerPoint file as readable text, in document order, or None for
    any other file. Until 2026-10-23 read_file returned such a file's zip bytes decoded as
    text -- unreadable, so a model could not check a document it had just made (seen on
    the sw test box: the verifier asked for a read-back that was impossible, and a retry
    then appended a second total row and a second conclusion to a finished report)."""
    suffix = p.suffix.lower()
    lines: list[str] = []
    if suffix == ".docx":
        import docx

        document = docx.Document(str(p))
        tables = iter(document.tables)
        paragraphs = iter(document.paragraphs)
        for element in document.element.body.iterchildren():
            kind = element.tag.rsplit("}", 1)[-1]
            if kind == "p":
                paragraph = next(paragraphs)
                if paragraph.text.strip():
                    style = paragraph.style.name if paragraph.style is not None else ""
                    lines.append(f"[{style}] {paragraph.text}" if style and style != "Normal" else paragraph.text)
            elif kind == "tbl":
                lines.append("[table]")
                for row in next(tables).rows:
                    lines.append(" | ".join(cell.text for cell in row.cells))
                lines.append("[/table]")
    elif suffix == ".xlsx":
        import openpyxl

        workbook = openpyxl.load_workbook(str(p), data_only=False)
        for sheet in workbook.worksheets:
            lines.append(f"[sheet] {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                if any(cell is not None for cell in row):
                    lines.append(" | ".join("" if cell is None else str(cell) for cell in row))
    elif suffix == ".pptx":
        import pptx

        for number, slide in enumerate(pptx.Presentation(str(p)).slides, 1):
            lines.append(f"[slide {number}]")
            for shape in slide.shapes:
                if shape.has_text_frame and shape.text_frame.text.strip():
                    lines.append(shape.text_frame.text)
                if getattr(shape, "has_table", False) and shape.has_table:
                    for row in shape.table.rows:
                        lines.append(" | ".join(cell.text for cell in row.cells))
    else:
        return None
    return "\n".join(lines) if lines else "(the document has no text)"


async def read_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    p = Path(args["path"])
    if not p.exists():
        raise FileNotFoundError(f"No such file: {p}")
    if not p.is_file():
        raise IsADirectoryError(f"Not a file: {p}")
    try:
        office_text = _office_as_text(p)
    except Exception as exc:  # noqa: BLE001 -- a damaged or unreadable document is said so, not shown as bytes
        return {"text": f"Could not read {p} as a document: {exc}", "is_error": True}
    if office_text is not None:
        truncated = len(office_text) > MAX_READ_BYTES
        return {"text": office_text[:MAX_READ_BYTES] + (f"\n\n[... truncated, {len(office_text)} characters ...]" if truncated else "")}
    # Only what is shown is read: the whole file used to be read into memory first (a video or an archive of
    # gigabytes, for 200 KB of it).
    size = p.stat().st_size
    with open(p, "rb") as f:
        data = f.read(MAX_READ_BYTES)
    text = _decode_for_reading(data)
    if text is None:
        return {"text": (f"{p} is not a text file ({size} bytes of binary data). For an image use describe_local_image, "
                         "for a PDF read_document_pages, for a Word/Excel/PowerPoint file read_file reads its text; "
                         "open_file opens anything in its own program.")}
    if size > MAX_READ_BYTES:
        text += f"\n\n[... truncated, file is {size} bytes, only the first {MAX_READ_BYTES} shown ...]"
    return {"text": text}


async def write_file(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    p = Path(args["path"])
    content = args["content"]
    append = bool(args.get("append", False))
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a" if append else "w", encoding="utf-8", newline="") as f:
        f.write(content)
    verb = "Appended to" if append else "Wrote"
    return {"text": f"{verb} {p} ({len(content)} characters)."}


async def describe_local_image(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """Per explicit instruction (2026-09-15): describe_image_cheap
    (voice_api.py) used to be wired up ONLY for app_browser's own
    screenshots -- not a deliberate restriction, just never generalized.
    Confirmed live as a real, costly gap: with no cheap way to check an
    arbitrary local image file, the model fell back to the native Read
    tool for routine "did this save correctly" checks -- Read puts the
    FULL image (raw base64) into Claude's own context permanently (a
    single real conversation accumulated ~48MB across 41 such reads this
    way). This is the same cheap Camerlengo ai:describeImage call
    app_browser_describe already uses, just for any local file instead of
    only a live embedded-browser screenshot."""
    p = Path(args["path"])
    if not p.exists():
        return {"text": f"No such file: {p}", "is_error": True}
    if p.suffix.lower() not in _IMAGE_EXT:
        return {"text": f"Not a recognized image file (by extension): {p}", "is_error": True}
    from app.plugins.voice_api import describe_image_cheap

    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    try:
        result = await describe_image_cheap(b64)
    except Exception as exc:
        return {"text": f"Could not describe {p}: {exc}", "is_error": True}
    return {"text": str(result.get("description") or "(no description returned)")}


MAX_DOCUMENT_PAGES_PER_CALL = 15


async def read_document_pages(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    """Per explicit instruction (2026-09-15): "Большие многостраничные
    документы должны анализировать по частям... Никогда документ целиком"
    -- the same reasoning as describe_local_image's own docstring, for
    multi-page documents instead of images: the native Read tool hands
    the model a WHOLE PDF's raw bytes/rendered pages at once with no
    per-page control, which is exactly what silently produced the
    41-image/~48.5MB context-bloat incident this same day (images there,
    but the identical failure shape applies to documents). Use this
    instead -- extracts and returns ONLY the requested page range's plain
    text, nothing else ever touches your context."""
    p = Path(args["path"])
    if not p.exists():
        return {"text": f"No such file: {p}", "is_error": True}
    if p.suffix.lower() != ".pdf":
        return {"text": f"Not a PDF (by extension): {p} -- use read_file for plain text or describe_local_image for images.", "is_error": True}
    page_start = int(args.get("page_start") or 1)
    requested_count = args.get("page_count")
    page_count = min(int(requested_count), MAX_DOCUMENT_PAGES_PER_CALL) if requested_count else MAX_DOCUMENT_PAGES_PER_CALL
    from app.pdf_pages import extract_pdf_page_texts, format_pages_for_model, PdfPageError

    try:
        page_texts, total_pages = extract_pdf_page_texts(p.read_bytes(), page_start=page_start, page_count=page_count)
    except PdfPageError as exc:
        return {"text": f"Could not read {p}: {exc}", "is_error": True}
    if not page_texts:
        return {"text": f"{p} has {total_pages} page(s) -- nothing at page {page_start}."}
    text = format_pages_for_model(page_texts, page_start, total_pages)
    next_page = page_start + len(page_texts)
    if next_page <= total_pages:
        text += f"\n\n[{total_pages - next_page + 1} more page(s) beyond this range -- call again with page_start={next_page} to continue.]"
    return {"text": text}


async def list_directory(args: dict[str, Any], _rp: Any) -> dict[str, Any]:
    p = Path(args["path"])
    if not p.exists():
        raise FileNotFoundError(f"No such directory: {p}")
    if not p.is_dir():
        raise NotADirectoryError(f"Not a directory: {p}")
    entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    # A folder of thousands of entries (System32, node_modules) went into the model's context whole.
    entries, not_shown = cap_count(entries, LIST_MAX_COUNT)
    lines = []
    for e in entries:
        try:
            size = e.stat().st_size if e.is_file() else None
        except OSError:
            size = None
        lines.append(f"{'[dir] ' if e.is_dir() else ''}{e.name}" + (f" ({size} bytes)" if size is not None else ""))
    if not lines:
        return {"text": f"{p} is empty."}
    if not_shown:
        lines.append(f"[... {not_shown} more entries not shown (folders first, then files, by name) -- "
                     "list a subfolder, or open the folder for the owner with open_file ...]")
    return {"text": "\n".join(lines)}


PLUGIN = Plugin(
    name="files",
    tools=[
        PluginTool(
            "open_file",
            "Open a local file for the user. Documents, spreadsheets, presentations and PDF (docx, xlsx, pptx, odt, "
            "csv, pdf ...) open in the cloud OnlyOffice editor, and what is saved there comes back to the file: this "
            "is the default, never start a system program or a shell command for them instead. Other files open in "
            "the system's program for that type. system_app=true only when the user asks for the program of their "
            "computer.",
            {"path": str, "system_app": bool | None}, open_file,
        ),
        PluginTool(
            "read_file",
            "Read a local text file's contents. Works on any plain-text file (code, logs, .md/.txt/.csv, etc.). "
            "Large files are truncated with a note rather than refused.",
            {"path": str}, read_file,
        ),
        PluginTool(
            "write_file",
            "Create or overwrite a local text file with the given content, creating any missing parent "
            "directories. Set append=true to add to an existing file instead of replacing it. This is your "
            "general-purpose way to produce a real file on disk (a draft, a data export, a generated document's "
            "source text, etc.) -- use it directly instead of telling the user you can't create files.",
            {"path": str, "content": str, "append": bool | None}, write_file,
        ),
        PluginTool(
            "list_directory",
            "List the files and subdirectories directly inside a local directory (not recursive), with file "
            "sizes. Use this to see what's already there before reading/writing a file, or to find a file "
            "whose exact name you don't know.",
            {"path": str}, list_directory,
        ),
        PluginTool(
            "describe_local_image",
            "Get a cheap text description of a local image file (png/jpg/gif/webp/bmp) WITHOUT putting the "
            "actual image bytes into your own context -- prefer this over the Read tool whenever you're just "
            "sanity-checking that a file saved correctly, looks roughly right, or matches what you expect "
            "(e.g. after generating or saving an image). It costs a separate, cheap call instead of your own "
            "context/tokens, but Read is a real, unavoidable cost every time and stays in your context for the "
            "rest of the conversation. Only reach for Read on an image when you genuinely need to look closely "
            "yourself (fine visual detail, exact colors/layout, reading small text in the image) -- something a "
            "text description can't give you.",
            {"path": str}, describe_local_image,
        ),
        PluginTool(
            "read_document_pages",
            "Read a local multi-page PDF's TEXT ONLY, a limited page range at a time (default up to "
            f"{MAX_DOCUMENT_PAGES_PER_CALL} pages per call, starting at page_start, default 1) -- prefer this over "
            "the Read tool for any PDF, especially a multi-page one: Read hands you the whole document's raw "
            "bytes/rendered pages at once, permanently, with no per-page control, which is exactly what causes "
            "runaway context growth on any document of real size. Call it again with a later page_start to keep "
            "reading further pages -- the result tells you how many pages remain. Scanned/image-only pages "
            "return no extractable text (not OCR'd).",
            {"path": str, "page_start": int | None, "page_count": int | None}, read_document_pages,
        ),
    ],
)
