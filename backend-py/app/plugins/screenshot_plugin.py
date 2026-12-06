"""take_screenshot -- the screen as a PNG. Windows: in-process GDI capture
via app.plugins._win32 (2026-10-24; was the C# capture.exe, with the same
options: the whole virtual screen or one monitor, an optional crop and a
maxWidth downscale). Linux: mss (below).
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from typing import Any

from app.policies import prefer_cropped_screenshots_instruction


def _downscale_rgb(data: bytes, width: int, height: int, max_width: int) -> tuple[bytes, int, int]:
    """Pure-Python nearest-neighbor downscale on raw RGB bytes (3 bytes/
    pixel, what mss.tools.to_png expects) -- avoids pulling in Pillow/
    numpy as a new dependency just for the rare maxWidth case. Screenshot-
    sized images, called occasionally (not a hot loop), so the plain
    Python loop cost is fine."""
    if width <= max_width:
        return data, width, height
    new_width = max_width
    new_height = max(1, round(height * new_width / width))
    out = bytearray(new_width * new_height * 3)
    for ny in range(new_height):
        sy = min(height - 1, ny * height // new_height)
        src_row = sy * width * 3
        dst_row = ny * new_width * 3
        for nx in range(new_width):
            sx = min(width - 1, nx * width // new_width)
            out[dst_row + nx * 3 : dst_row + nx * 3 + 3] = data[src_row + sx * 3 : src_row + sx * 3 + 3]
    return bytes(out), new_width, new_height


async def _take_screenshot_mac(args: dict[str, Any]) -> dict[str, Any]:
    import asyncio

    from app.plugins import _mac_capture
    from app.plugins._image_util import crop_and_downscale, to_png

    monitor = int(args["monitor"]) if args.get("monitor") is not None else None
    crop = None
    if all(args.get(k) is not None for k in ("x", "y", "width", "height")):
        crop = (int(args["x"]), int(args["y"]), int(args["width"]), int(args["height"]))
    max_width = int(args["maxWidth"]) if args.get("maxWidth") is not None else None

    def grab() -> tuple[bytes, int, int]:
        image = crop_and_downscale(_mac_capture.grab_screen(monitor), crop, max_width)
        return to_png(image), image.width, image.height

    png_bytes, width, height = await asyncio.to_thread(grab)
    save_path = args.get("savePath")
    if save_path:
        Path(save_path).write_bytes(png_bytes)
    return {
        "text": f"Captured {width}x{height}" + (f" and saved to {save_path}" if save_path else ""),
        "image_base64": base64.b64encode(png_bytes).decode("ascii"),
        "mime_type": "image/png",
    }


async def _take_screenshot_linux(args: dict[str, Any]) -> dict[str, Any]:
    """Linux port (2026-10-04): mss grabs the screen directly via X11
    (XGetImage) -- no native exe, no subprocess. mss.tools.to_png needs no
    Pillow (pure zlib), matching this project's no-new-heavy-deps posture."""
    import asyncio

    import mss
    import mss.tools

    def _grab() -> tuple[bytes, int, int]:
        with mss.mss() as sct:
            if args.get("monitor") is not None:
                # mss.monitors[0] is the combined virtual screen; individual
                # monitors start at index 1 -- same "monitor 0 = first real
                # monitor" convention the Windows capture.exe tool uses.
                region = dict(sct.monitors[int(args["monitor"]) + 1])
            else:
                region = dict(sct.monitors[0])
            if all(args.get(k) is not None for k in ("x", "y", "width", "height")):
                region = {
                    "left": region["left"] + int(args["x"]), "top": region["top"] + int(args["y"]),
                    "width": int(args["width"]), "height": int(args["height"]),
                }
            shot = sct.grab(region)
            return bytes(shot.rgb), shot.width, shot.height

    data, width, height = await asyncio.to_thread(_grab)
    max_width = args.get("maxWidth")
    if max_width is not None and width > int(max_width):
        data, width, height = await asyncio.to_thread(_downscale_rgb, data, width, height, int(max_width))
    png_bytes = mss.tools.to_png(data, (width, height), output=None)
    save_path = args.get("savePath")
    if save_path:
        Path(save_path).write_bytes(png_bytes)
    return {
        "text": f"Captured {width}x{height}" + (f" and saved to {save_path}" if save_path else ""),
        "image_base64": base64.b64encode(png_bytes).decode("ascii"),
        "mime_type": "image/png",
    }


async def take_screenshot(args: dict[str, Any], _report_progress: Any) -> dict[str, Any]:
    if sys.platform == "darwin":
        return await _take_screenshot_mac(args)
    if sys.platform != "win32":
        return await _take_screenshot_linux(args)

    import asyncio

    from app.plugins import _win32 as win

    # .get(k) is not None, not "k in args" -- an optional field the model
    # doesn't care about can arrive as an explicit {"field": null} instead
    # of simply being omitted; treat both the same.
    monitor = int(args["monitor"]) if args.get("monitor") is not None else None
    crop = None
    if all(args.get(k) is not None for k in ("x", "y", "width", "height")):
        crop = (int(args["x"]), int(args["y"]), int(args["width"]), int(args["height"]))
    max_width = int(args["maxWidth"]) if args.get("maxWidth") is not None else None

    def grab() -> tuple[bytes, int, int]:
        image = win.screenshot(monitor, crop, max_width)
        return win.to_png(image), image.width, image.height

    image_bytes, width, height = await asyncio.to_thread(grab)
    save_path = args.get("savePath")
    if save_path:
        Path(save_path).write_bytes(image_bytes)
    return {
        "text": f"Captured {width}x{height}" + (f" and saved to {save_path}" if save_path else ""),
        "image_base64": base64.b64encode(image_bytes).decode("ascii"),
        "mime_type": "image/png",
    }


from app.plugins.loader import Plugin, PluginTool  # noqa: E402 -- avoid a circular import at module load

PLUGIN = Plugin(
    name="windows-screenshot",
    usage_instructions=prefer_cropped_screenshots_instruction(),
    tools=[
        PluginTool(
            name="take_screenshot",
            description=(
                "Captures the Windows screen and returns it as a PNG image. By default captures the full "
                "virtual screen (all monitors combined); pass 'monitor' to capture a single monitor by its "
                "zero-based index. Optional x/y/width/height crop a sub-rectangle out of the captured bitmap, "
                "and maxWidth downscales proportionally if the result is wider than that."
            ),
            input_schema={
                "monitor": int | None, "savePath": str | None,
                "x": int | None, "y": int | None, "width": int | None, "height": int | None, "maxWidth": int | None,
            },
            handler=take_screenshot,
        )
    ],
)
