"""The open game project of a builder tab, on this computer's disk, and the Ferret release beside it (PLAN-FERRET-CAROLINE-AGENT stage 3).

RoCat says where they are: the project's folder through its control port (GET /ferret/projects/<id>/dir, CAROLINE_ROCAT_CONTROL and _TOKEN), the release in
CAROLINE_FERRET_RELEASE_DIR. With the folder known, the Claude CLI's own tools (Read, Grep, Glob, Edit, Write, Bash) work on the project and read the release,
and the editor takes what she changes on the disk. A RoCat without the route (or a hosted editor, where the files are the page's) keeps the project tools only."""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

from app import pseudo_tab
from app.logging_setup import log_event

TIMEOUT_S = 5.0


def project_id(tab_id: str) -> str | None:
    """The builder's tab of a project is "p-<project id>"; a background session of it carries the same project."""
    real = pseudo_tab.real_tab_id_from_pseudo(tab_id or "")
    return real[2:] if real.startswith("p-") and len(real) > 2 else None


def project_dir(tab_id: str) -> str | None:
    control, token = os.environ.get("CAROLINE_ROCAT_CONTROL"), os.environ.get("CAROLINE_ROCAT_CONTROL_TOKEN")
    pid = project_id(tab_id)
    if not (control and token and pid):
        return None
    url = f"http://{control}/ferret/projects/{urllib.parse.quote(pid, safe='')}/dir"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"X-RoCat-Token": token}), timeout=TIMEOUT_S) as res:
            path = str(json.loads(res.read().decode("utf-8")).get("dir") or "")
    except Exception as exc:  # noqa: BLE001 -- an older RoCat has no such route: she works through the project tools
        log_event("engine", "ferret_project_dir_unknown", tab_id=tab_id, error=str(exc)[:200])
        return None
    return path if path and os.path.isdir(path) else None


def release_dir() -> str | None:
    path = os.environ.get("CAROLINE_FERRET_RELEASE_DIR") or ""
    return path if path and os.path.isdir(path) else None


def clause(project: str) -> str:
    """What the system prompt says about the files on the disk."""
    lines = [
        "YOUR FILES ARE ON THIS COMPUTER'S DISK",
        f"The open project is the folder {project}. Read, search and change it with your own tools (Read, Grep, Glob, Edit, Write, Bash), "
        "by absolute path; the editor takes each change into the running game by itself. The project_* tools reach the same files through "
        "the editor page and are not needed for them. The viewer, the GPU jobs, the library and publishing stay with their own tools.",
    ]
    release = release_dir()
    if release:
        lines.append(
            f"The Ferret release you build with is in {release}: skills/ (how each thing is done), types/ (every name and signature), "
            "sources/ (the engine's source). Search it with Grep before you build something by hand: what a game needs is usually there. "
            "Read files whole. Do not write into that folder.")
        cli = os.path.join(release, "tools", "ferret", "ferret.mjs")
        if os.path.isfile(cli):
            lines.append(f'The Ferret command line checks and builds the project without the editor: node "{cli}" check "{project}" '
                         f'and node "{cli}" build "{project}". Use no more than 8 processor cores.')
            if os.path.isdir(os.path.join(release, "tools", "aircraft")):
                lines.append(f'An aircraft from its drawings is modelled with the same command: node "{cli}" aircraft <aircraft.json> --tag v1 '
                             '--out <folder> paints, builds, checks, renders and overlays one version on the drawings in Blender '
                             '(the skill ferret-aircraft says how; Blender and its Python are already set for it, blender_ensure gives Blender\'s path).')
    return "\n".join(lines)
