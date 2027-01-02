"""Caroline's embedded browser on every platform: one persistent, labeled
window per site ("whatsapp", "facebook", ...), each a separate process of the
bundled Chromium (the build of web_browser.py, dist/browsers), launched through
Playwright with its own profile folder.

It is the single kind of browser Caroline has (owner, 2026-11-24): the Windows
WebView2 windows of Caroline.NativeHost.exe were replaced by this, the way
Linux had it since 2026-10-04. The same label's profile serves two modes:
  * visible -- a window (`--app=<url>`: no address bar or tabs, so the
    window's client area IS the page viewport); the person signs in here once;
  * headless -- the same Chromium without a window, on the SAME profile folder,
    so the sign-in, cookies and the site's storage carry over as they are.
A profile folder can be open in one Chromium process only, so a label is in
one mode at a time; set_mode() closes the one and opens the other on the same
profile and page address.

app_browser_cdp.py (snapshot/find/click/type/press_key/evaluate) takes only a
CDP port number, so it works on any window of this module unchanged.

Hosted by RoCat (_rocat_tabs.active()), a label is a tab of RoCat instead: no process and no profile of its own.
"visible" brings the tab to the person, "headless" leaves it behind theirs.
"""

from __future__ import annotations

import asyncio
import ctypes
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

from app.phone import ON_PHONE

try:
    from playwright.async_api import BrowserContext, Page
    from playwright.async_api import async_playwright
except ImportError:
    # a phone (RoCat for Android, app/phone.py) has no Playwright and no app browser: the channels app.main loads import this
    # module, so it loads, and only a use of the browser fails
    if not ON_PHONE:
        raise
    BrowserContext = Page = async_playwright = None

from app.plugins import _rocat_tabs as rocat
from app.plugins import app_browser_cdp as cdp
from app.rocat_proxy import playwright_proxy
from app.web_browser import browser_user_agent, bundled_chromium_path
from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR

if sys.platform == "win32":
    from app.plugins import _win32 as win32
elif ON_PHONE:
    pass  # no windows of other programs on a phone (and no X server): the browser that would use them is not there either
else:
    from app.plugins._desktop import input_ as x11
    from app.plugins._desktop import window as x11win

PROFILES_DIR = Path(WORKSPACE_DIR) / "app_browser_profiles"


class _Window:
    __slots__ = ("label", "context", "page", "port", "headless", "on_screen")

    def __init__(self, label: str, context: BrowserContext, page: Page, port: int, headless: bool) -> None:
        self.label = label
        self.context = context
        self.page = page
        self.port = port
        self.headless = headless
        self.on_screen = False


_windows: dict[str, _Window] = {}
_modes: dict[str, bool] = {}   # label -> headless; a label keeps the mode it was last put in
# A window the person has no use for stands off screen (2026-12-02): a real window, so sites treat it as one,
# but out of sight. It comes on screen only for them -- a sign-in, a check, or their wish to look.
OFF_SCREEN = (-32000, -32000)
ON_SCREEN = (80, 60)
WINDOW_SIZE = (1366, 900)
# Off screen it counts as covered; without these Chromium would stop drawing it and slow its timers.
_UNSEEN_ARGS = ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling", "--disable-features=CalculateNativeWinOcclusion"]
_open_lock = asyncio.Lock()
_playwright_instance: Any = None
_playwright_lock = asyncio.Lock()


def _driver_dead(pw: Any) -> bool:
    """Playwright's driver process is gone: every call on it and on what it opened fails with "Connection closed while
    reading from the driver"."""
    # 2027-01-01 live: the driver died at 17:55 and this said "alive" for 45 minutes. When the driver's pipe ends,
    # Playwright puts the error on the transport's on_error_future; _closed_error is set only by a deliberate stop.
    try:
        connection = pw._impl_obj._connection  # noqa: SLF001 -- no public sign of it
    except AttributeError:
        return False
    if getattr(connection, "_closed_error", None) is not None:
        return True
    failed = getattr(getattr(connection, "_transport", None), "on_error_future", None)
    return failed is not None and failed.done()


async def _get_playwright() -> Any:
    global _playwright_instance
    async with _playwright_lock:
        if _playwright_instance is not None and _driver_dead(_playwright_instance):
            # 2026-12-31 live: the driver died while she opened her WhatsApp, and every later call of hers failed the
            # same way, every 5 s, until RoCat was restarted. A new driver, and nothing kept of the dead one's.
            log_event("plugin:appbrowser", "playwright_driver_restarted", windows=len(_windows))
            _playwright_instance = None
            _windows.clear()
            cdp._cache.clear()  # noqa: SLF001 -- its pages are the dead driver's too
            rocat.forget()
        if _playwright_instance is None:
            _playwright_instance = await async_playwright().start()
        return _playwright_instance


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _place(window: _Window, on_screen: bool) -> None:
    """Puts a headed window on or off screen over CDP (Browser.setWindowBounds). Both are set explicitly: the
    profile remembers where the window last stood."""
    left, top = ON_SCREEN if on_screen else OFF_SCREEN
    session = await window.context.new_cdp_session(window.page)
    try:
        window_id = (await session.send("Browser.getWindowForTarget"))["windowId"]
        await session.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}})
        await session.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {
            "left": left, "top": top, "width": WINDOW_SIZE[0], "height": WINDOW_SIZE[1]}})
    finally:
        await session.detach()
    window.on_screen = on_screen


async def _launch(label: str, url: str | None, headless: bool, on_screen: bool = False) -> _Window:
    pw = await _get_playwright()
    profile_dir = PROFILES_DIR / label
    profile_dir.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    target_url = url or "about:blank"
    args = [f"--remote-debugging-port={port}", "--disable-blink-features=AutomationControlled"]
    options: dict[str, Any] = {"headless": headless, "user_agent": browser_user_agent()}
    if headless:
        options["viewport"] = {"width": 1366, "height": 900}
    else:
        args.append(f"--app={target_url}")
        options["no_viewport"] = True
        if not on_screen:
            args += [f"--window-position={OFF_SCREEN[0]},{OFF_SCREEN[1]}",
                     f"--window-size={WINDOW_SIZE[0]},{WINDOW_SIZE[1]}", *_UNSEEN_ARGS]
    # --disable-gpu: confirmed live (WSL2 + WSLg, 2026-10-04) that page.screenshot() fails against
    # that GPU compositing path; software rendering fixed it. Kept for every Linux desktop so as
    # not to depend on a stranger's GPU driver. Windows keeps the GPU.
    if sys.platform.startswith("linux"):
        args.append("--disable-gpu")
    chromium = bundled_chromium_path()
    if chromium is not None:
        options["executable_path"] = str(chromium)   # a dev tree without it uses Playwright's own lookup
    if (proxy := playwright_proxy()) is not None:
        options["proxy"] = proxy   # in RoCat she goes out the browser's way (app/rocat_proxy.py)
    # A window nobody is to see must not take the keyboard from what the person is typing into.
    focused = ctypes.windll.user32.GetForegroundWindow() if sys.platform == "win32" and not (headless or on_screen) else 0
    context = await pw.chromium.launch_persistent_context(str(profile_dir), args=args, **options)
    page = context.pages[0] if context.pages else await context.new_page()
    if headless and url:
        await rocat.goto(page, url)
    window = _Window(label, context, page, port, headless)
    if not headless:
        try:
            await _place(window, on_screen)
        except Exception as exc:  # noqa: BLE001
            log_event("plugin:appbrowser", "window_place_failed", label=label, error=str(exc)[:200])
        if focused:
            ctypes.windll.user32.SetForegroundWindow(focused)
    return window


async def _close_window_process(window: _Window) -> None:
    """Close the label's Chromium and wait until it lets go of the profile folder. A plain
    context.close() hangs on a window opened with --app (measured 2026-11-25: 30 s and no end),
    so it gets a few seconds, then the browser is asked to quit over CDP (Browser.close)."""
    try:
        await asyncio.wait_for(window.context.close(), 6)
        return
    except Exception:
        pass
    try:
        pw = await _get_playwright()
        remote = await asyncio.wait_for(pw.chromium.connect_over_cdp(f"http://127.0.0.1:{window.port}"), 10)
        session = await remote.new_browser_cdp_session()
        try:
            await asyncio.wait_for(session.send("Browser.close"), 10)
        except Exception:
            pass   # the browser quits before it can answer
    except Exception:
        pass
    await asyncio.sleep(1.0)


async def _open_window(label: str, url: str | None, headless: bool | None = None,
                       on_screen: bool | None = None) -> _Window:
    # In RoCat the window of her own account is on the screen only when it is to be shown: nobody looks at it otherwise.
    usual = rocat.active() and rocat.account_context(label) is not None and not on_screen
    want = _modes.get(label, usual) if headless is None else headless
    if _playwright_instance is not None and _driver_dead(_playwright_instance):
        await _get_playwright()   # its windows are dropped: they are opened again below
    existing = _windows.get(label)
    if existing is not None and existing.page.is_closed():
        _windows.pop(label, None)
        existing = None
    if rocat.active():
        return await _open_tab(label, url, want, on_screen, existing)
    if existing is not None and existing.headless == want:
        if not want and on_screen is not None and on_screen != existing.on_screen:
            await _place(existing, on_screen)   # None leaves it where it is: the person may be using it
        if url:
            await rocat.goto(existing.page, url)
        return existing
    if existing is not None:
        # The other mode: the profile folder is released first, then reopened at the same page.
        url = url or existing.page.url
        _windows.pop(label, None)
        await _close_window_process(existing)
    window = await _launch(label, url, want, bool(on_screen))
    _windows[label] = window
    _modes[label] = want
    return window


async def _open_tab(label: str, url: str | None, headless: bool, on_screen: bool | None,
                    existing: _Window | None) -> _Window:
    if existing is None:
        pw = await _get_playwright()
        page = await rocat.open_tab(pw, label, url, in_sight=bool(on_screen) and not headless)
        existing = _Window(label, page.context, page, rocat.next_key(), headless)
        _windows[label] = existing
        # app_browser_cdp works on this very tab under the window's stand-in port.
        cdp._cache[existing.port] = cdp._Cached(page.context.browser, page)
    elif url:
        await rocat.goto(existing.page, url)
        await rocat.note(label, existing.page)
    existing.headless = _modes[label] = headless
    if on_screen and not headless:
        await rocat.show(existing.page)
    elif headless:
        await rocat.put_away(label)
    existing.on_screen = bool(on_screen) and not headless
    return existing


async def open_window(label: str, url: str | None, headless: bool | None = None,
                      on_screen: bool | None = None) -> dict[str, Any]:
    async with _open_lock:
        window = await _open_window(label, url, headless, on_screen)
    return {"label": label, "cdpPort": window.port, "url": window.page.url, "headless": window.headless,
            "onScreen": window.on_screen}


async def set_mode(label: str, headless: bool) -> dict[str, Any]:
    """Move a label between a visible window and the headless browser, on the same profile."""
    async with _open_lock:
        window = await _open_window(label, None, headless)
    return {"label": label, "cdpPort": window.port, "url": window.page.url, "headless": window.headless}


async def navigate(label: str, url: str) -> dict[str, Any]:
    async with _open_lock:
        window = await _open_window(label, url)
    return {"label": label, "url": window.page.url}


async def close_window(label: str) -> dict[str, Any]:
    window = _windows.pop(label, None)
    _modes.pop(label, None)
    if window is not None:
        if rocat.active():
            cdp._cache.pop(window.port, None)
            await rocat.close(label, window.page)
        else:
            await _close_window_process(window)
    return {"label": label, "closed": window is not None}


async def close_task_tabs(session: str) -> list[str]:
    """The end of a task in RoCat: the tabs the session worked in close (_rocat_tabs.close_session_tabs). -> the labels."""
    if not rocat.active():
        return []
    async with _open_lock:
        closed = await rocat.close_session_tabs(await _get_playwright(), session)
        for label in closed:
            window = _windows.pop(label, None)
            _modes.pop(label, None)
            if window is not None:
                cdp._cache.pop(window.port, None)
        # another name of a closed tab
        for label, window in list(_windows.items()):
            if window.page.is_closed():
                _windows.pop(label, None)
                cdp._cache.pop(window.port, None)
    return closed


async def list_windows() -> list[dict[str, Any]]:
    result = []
    for label, window in list(_windows.items()):
        if window.page.is_closed():
            _windows.pop(label, None)
            continue
        result.append({"label": label, "url": window.page.url, "headless": window.headless, "onScreen": window.on_screen})
    return result


async def get_port(label: str) -> int | None:
    window = _windows.get(label)
    if window is None or (rocat.active() and window.page.is_closed()):
        return None   # the person closed her tab: the next open makes it again
    return window.port


async def get_cookies(label: str, url: str) -> list[dict[str, Any]]:
    """Added 2026-10-21 (Linux parity pass, messenger-integrations testing
    plan): messenger_channel.py's Facebook login flow polls this to detect
    when the user finishes logging in by hand. On Windows this goes through
    AppBrowserHost.cs's own /get_cookies (WebView2's native CookieManager,
    returning {"key": ..., "value": ...} per cookie) -- Playwright's own
    `BrowserContext.cookies()` is the direct equivalent here, just reshaped
    to that same {"key", "value"} field naming so the caller needs no
    platform branch of its own for the shape, only for which function to call."""
    window = _windows.get(label)
    if window is None:
        return []
    cookies = await window.context.cookies([url])
    return [{"key": c["name"], "value": c["value"]} for c in cookies]


async def screenshot(label: str, x: int | None, y: int | None, width: int | None, height: int | None, max_width: int | None) -> dict[str, Any]:
    """Playwright's own page.screenshot() (a real CDP Page.captureScreenshot
    call) in place of the Windows HTTP bridge's PrintWindow-based capture --
    strictly BETTER fidelity here, since it renders the page's own content
    directly rather than depending on screen occlusion state at all."""
    import base64

    window = await _open_window(label, None)
    clip = None
    if all(v is not None for v in (x, y, width, height)):
        clip = {"x": x, "y": y, "width": width, "height": height}

    if rocat.active():
        return {"imageBase64": await rocat.screenshot(window.page, clip, max_width)}

    # maxWidth without a crop: shrink the viewport itself before capturing,
    # so Chromium renders (and CDP captures) at the smaller size directly --
    # no post-capture image resizing/new dependency needed. Combined with a
    # crop at the same time, honor the crop exactly and skip the downscale
    # instead of rescaling clip coordinates against a resized viewport too
    # (a real, documented simplification, not silently dropped).
    if clip is None and max_width is not None:
        original_viewport = window.page.viewport_size
        if original_viewport and original_viewport["width"] > max_width:
            new_height = max(1, round(original_viewport["height"] * max_width / original_viewport["width"]))
            await window.page.set_viewport_size({"width": max_width, "height": new_height})
            try:
                png_bytes = await window.page.screenshot(type="png")
            finally:
                await window.page.set_viewport_size(original_viewport)
            return {"imageBase64": base64.b64encode(png_bytes).decode("ascii")}

    png_bytes = await window.page.screenshot(clip=clip, type="png")
    return {"imageBase64": base64.b64encode(png_bytes).decode("ascii")}


async def scroll(label: str, ref: str | None, selector: str | None, x: int | None, y: int | None, clicks: int | None) -> dict[str, Any]:
    window = await _open_window(label, None)
    delta_y = -(clicks if clicks is not None else -3) * 100
    if ref or selector:
        locator = cdp._resolve_target(window.page, ref, selector)
        await locator.scroll_into_view_if_needed()
        box = await locator.bounding_box()
        if box:
            await window.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    elif x is not None and y is not None:
        await window.page.mouse.move(x, y)
    await window.page.mouse.wheel(0, delta_y)
    return {"label": label, "scrolled": delta_y}


async def click_coords(label: str, x: int, y: int, button: str | None) -> dict[str, Any]:
    """Raw viewport-coordinate click -- Playwright's page.mouse.click is a
    real CDP Input.dispatchMouseEvent, trusted by the page the same way a
    genuine OS click is (unlike a JS-dispatched synthetic DOM event), so
    this covers the Windows x,y path's "always does a real... click"
    contract without needing the OS-level escalation below."""
    window = await _open_window(label, None)
    await window.page.mouse.click(x, y, button=(button or "left").lower())
    return {"label": label, "clicked": [x, y]}


async def real_os_click(label: str, ref: str | None, selector: str | None) -> dict[str, Any]:
    """OS-level escalation (the Linux analog of the Windows real:true
    path): finds the element's viewport box via CDP, then the OS window
    whose title matches the page's current document.title (via
    _x11_window -- X11 window properties don't expose which Chromium
    instance/CDP port a window belongs to directly, but each window's
    title tracks its page's title, which IS something CDP can read
    precisely), and fires a genuine XTest click at their sum. Works
    exactly (no chrome-height guess) because --app mode leaves zero
    browser chrome, so the OS window's client rect IS the page viewport
    at offset (0, 0). Falls back to the CDP-level click if the window
    can't be matched or its screen position can't be resolved (e.g. the
    WSLg sentinel-geometry race _x11_window.py documents) rather than
    failing outright."""
    window = await _open_window(label, None)
    locator = cdp._resolve_target(window.page, ref, selector)
    await locator.scroll_into_view_if_needed()
    box = await locator.bounding_box()
    if rocat.active() and box:
        # A tab is driven over CDP alone (PLAN-NEXT section 3): its click is a trusted one already.
        return await click_coords(label, int(box["x"] + box["width"] / 2), int(box["y"] + box["height"] / 2), None)
    if not box:
        return await click_coords(label, 0, 0, None)  # best-effort, shouldn't normally happen
    cx_viewport, cy_viewport = int(box["x"] + box["width"] / 2), int(box["y"] + box["height"] / 2)

    target_window = await _matching_os_window(window)
    if target_window is None or target_window["x"] is None:
        return await click_coords(label, cx_viewport, cy_viewport, None)

    cx, cy = target_window["x"] + cx_viewport, target_window["y"] + cy_viewport
    if sys.platform == "win32":
        await asyncio.to_thread(win32.click_mouse, "Left", 1, cx, cy)
    else:
        await asyncio.to_thread(x11.click_mouse, cx, cy, "left")
    return {"label": label, "clicked_os_level": [cx, cy]}


def _win_client_origin(hwnd_hex: str) -> tuple[int, int] | None:
    from ctypes import wintypes
    point = wintypes.POINT(0, 0)
    if not ctypes.windll.user32.ClientToScreen(win32.parse_hwnd(hwnd_hex), ctypes.byref(point)):
        return None
    return point.x, point.y


async def _matching_os_window(window: _Window) -> dict[str, Any] | None:
    """The OS window of this label: the one whose title matches its page's title (a window of
    --app mode carries no browser chrome, so its client area is the page viewport at offset 0,0).
    {"x", "y"} = the client area's screen position, or None when no window matches."""
    if window.headless or not window.on_screen:
        return None   # an OS click cannot reach a window off screen; the page-level click does
    title = await window.page.title()
    if not title:
        return None
    if sys.platform == "win32":
        found = await asyncio.to_thread(win32.list_windows, title, "Chrome_WidgetWin", None, False)
        if not found:
            return None
        origin = _win_client_origin(found[0]["hwnd"])
        return {"x": origin[0], "y": origin[1], "hwnd": found[0]["hwnd"]} if origin else None
    found = await asyncio.to_thread(x11win.list_windows, title, None, None, False)
    if not found:
        return None
    if sys.platform == "darwin":
        # A macOS window keeps its title bar even without browser chrome: the page begins below it.
        inner = await window.page.evaluate("innerHeight")
        return {**found[0], "y": found[0]["y"] + max(0, found[0]["height"] - int(inner))}
    return found[0]


async def is_visible_on_top(label: str) -> dict[str, Any]:
    """Visible and not covered at its centre. Windows: the window at the centre point of the
    client area must be this window. Linux: only that the window is mapped (no stacking order
    there; a documented gap)."""
    window = _windows.get(label)
    if window is None or window.page.is_closed():
        return {"label": label, "visible": False, "reason": "not open"}
    if rocat.active():
        return {"label": label, "visible": await rocat.in_front(window.page)}
    if window.headless:
        return {"label": label, "visible": False, "reason": "headless: no window"}
    if not window.on_screen:
        return {"label": label, "visible": False, "reason": "off screen (open_app_browser show=true brings it on)"}
    found = await _matching_os_window(window)
    if found is None:
        return {"label": label, "visible": False}
    if sys.platform == "win32":
        from ctypes import wintypes
        size = await window.page.evaluate("[innerWidth, innerHeight]")
        point = wintypes.POINT(found["x"] + size[0] // 2, found["y"] + size[1] // 2)
        hit = ctypes.windll.user32.WindowFromPoint(point)
        root = ctypes.windll.user32.GetAncestor(hit, 2) if hit else 0   # GA_ROOT
        return {"label": label, "visible": root == win32.parse_hwnd(found["hwnd"])}
    return {"label": label, "visible": True}


async def fill_file_dialog(paths: list[str], _timeout_ms: int | None) -> dict[str, Any]:
    """Playwright's own filechooser event handles this far more directly
    than the Windows path's native-dialog-detection HTTP bridge call
    does: no OS dialog ever needs to appear at all, since Playwright can
    set the file input's files programmatically the instant a page
    triggers one. Attached per-page the moment a window opens would be
    cleaner, but this plugin's call site (app_browser_fill_file_dialog)
    isn't told WHICH label's dialog it's for -- matching the Windows
    tool's own "not tied to a specific labeled window" contract -- so
    this waits for a filechooser on whichever tracked page raises one
    first."""
    pending = [
        asyncio.ensure_future(w.page.wait_for_event("filechooser", timeout=(_timeout_ms or 15000)))
        for w in _windows.values() if not w.page.is_closed()
    ]
    if not pending:
        return {"filled": False, "reason": "no open app-browser windows"}
    done, pending_tasks = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
    for t in pending_tasks:
        t.cancel()
    for d in done:
        try:
            chooser = d.result()
        except Exception:
            continue
        await chooser.set_files(paths)
        return {"filled": True, "paths": paths}
    return {"filled": False, "reason": "no filechooser event observed"}


async def download(label: str, ref: str | None, selector: str | None, save_path: str) -> dict[str, Any]:
    """Click an element that starts a download and save the file to save_path."""
    window = await _open_window(label, None)
    locator = cdp._resolve_target(window.page, ref, selector)
    if rocat.active():
        target = Path(save_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            got, suggested = await rocat.download(window.page, locator.click, Path(folder))
            got.replace(target)
        return {"label": label, "saved": str(target), "suggestedName": suggested}
    async with window.page.expect_download(timeout=60000) as info:
        await locator.click()
    download_ = await info.value
    target = Path(save_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    await download_.save_as(str(target))
    return {"label": label, "saved": str(target), "suggestedName": download_.suggested_filename}


def list_profiles() -> list[dict[str, Any]]:
    """The labels that have a profile folder (a sign-in kept), open or not."""
    if rocat.active():
        return [{"label": name, "open": name in _windows, "headless": _modes.get(name)} for name in sorted(rocat.remembered())]
    if not PROFILES_DIR.is_dir():
        return []
    return [{"label": d.name, "open": d.name in _windows, "headless": _modes.get(d.name)}
            for d in sorted(PROFILES_DIR.iterdir()) if d.is_dir()]


async def forget_profile(label: str) -> dict[str, Any]:
    """Close the label and delete its profile folder: the sign-in, cookies and site storage go."""
    import re
    import shutil
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", label) or label in (".", ".."):
        return {"label": label, "deleted": False, "reason": "not a valid label"}
    if rocat.active():
        url = (rocat.remembered().get(label) or {}).get("url")
        if not url:
            return {"label": label, "deleted": False, "reason": "no such tab"}
        connected = await rocat.browser(await _get_playwright())
        await rocat.sign_out(connected.contexts[0], url)
        await close_window(label)
        rocat._remember(label, None)
        return {"label": label, "deleted": True, "note": "the site is signed out in RoCat, for the person too: the profile is shared"}
    await close_window(label)
    folder = PROFILES_DIR / label
    if not folder.is_dir():
        return {"label": label, "deleted": False, "reason": "no such profile"}
    await asyncio.sleep(0.5)   # the browser process lets go of its files
    shutil.rmtree(folder, ignore_errors=True)
    return {"label": label, "deleted": not folder.exists()}


def get_page(label: str) -> Page | None:
    """The live page of an open label (visible or headless), or None."""
    window = _windows.get(label)
    return window.page if window is not None and not window.page.is_closed() else None


def is_headless(label: str) -> bool | None:
    window = _windows.get(label)
    return window.headless if window is not None else None


def has_profile(label: str) -> bool:
    """A profile folder with content exists for the label: a sign-in may be kept in it."""
    if rocat.active() and label in rocat.remembered():
        return True   # a label of the standalone time (a folder below) is tried as a tab too
    folder = PROFILES_DIR / label
    try:
        return folder.is_dir() and any(folder.iterdir())
    except OSError:
        return False
