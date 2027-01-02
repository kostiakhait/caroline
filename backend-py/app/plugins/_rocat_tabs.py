"""Her labelled windows as tabs of the RoCat that hosts her, instead of separate Chromium processes.

RoCat opens its DevTools port on loopback and hands her the port and its token (CAROLINE_ROCAT_CDP_PORT/_TOKEN).
The tabs live in the person's own profile (the sign-ins are shared, PLAN-NEXT section 3) and are opened behind the
tab the person is looking at. A label remembers its tab (rocat_tabs.json in her workspace).

A tab that is not in front is not drawn, and then clicks, scrolling, screenshots and the file chooser hang. Two
DevTools settings keep hers drawn: a screencast (acknowledged slowly, so it costs little) and focus emulation --
a page of the headless browser she used before was "visible" all the time in the same way. They do not help while
the RoCat window itself is minimized.

Her own accounts (ACCOUNT_LABELS) live in profiles of their own, and a profile's tab stands in a window of its own. The
person has nothing to do in it (owner, 2027-01-02: a second RoCat window with her WhatsApp was on his screen all the
time), so it stands outside the screen and off the taskbar; it is on the screen only for a sign-in or when asked for.
(A page with no window at all, Target.createTarget "hidden", is never drawn: a screenshot of it hangs.)
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import socket
import sys
import time
import urllib.parse
import weakref
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # Playwright is only on a computer; on a phone (RoCat for Android) the tabs go by plain DevTools
    from playwright.async_api import Page

from app.logging_setup import log_event
from app.workspace_dir import WORKSPACE_DIR

_TABS_FILE = Path(WORKSPACE_DIR) / "rocat_tabs.json"
ACK_DELAY_S = 2.0   # one acknowledged frame in this time: the tab stays drawn, the capture costs little
_keys = itertools.count(1)
_lock = asyncio.Lock()
_browser: Any = None
_browser_session: Any = None
_awake: dict[Any, Any] = {}   # page -> its DevTools session
_hers: "weakref.WeakSet[Any]" = weakref.WeakSet()   # the tabs she opened for her labels; the rest are the person's


def retry_note() -> str:
    """The status-bar note while the pause after a failed attach lasts (owner's word 2026-12-28, PLAN-AKINAKES-AGENTS
    1b): the turn is not over, the browser is tried again -- said, so the pause does not read as a refusal."""
    if _waiting_until > time.monotonic():
        return f"Browser busy -- the turn goes on, trying again in {int(_waiting_until - time.monotonic()) + 1} s"
    if _failed and time.monotonic() - _failed[0] < FAIL_MEMORY_S:
        return f"Browser busy -- the turn will go on, next try in {int(FAIL_MEMORY_S - (time.monotonic() - _failed[0])) + 1} s"
    return ""


def active() -> bool:
    return bool(os.environ.get("CAROLINE_ROCAT_CDP_PORT") and os.environ.get("CAROLINE_ROCAT_CDP_TOKEN"))


def next_key() -> int:
    """A stand-in for a window's own CDP port: negative, so it is never mistaken for one."""
    return -next(_keys)


def remembered() -> dict[str, Any]:
    try:
        data = json.loads(_TABS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _owner() -> tuple[str, str]:
    """(her chat tab, the session working in it) of the call: a reminder's or an agent's own session works for the chat tab
    it belongs to. Kept with every tab of hers, on disk: whichever engine or account answers next knows her tabs."""
    from app import pseudo_tab
    from app.session_context import get_tab_id

    session = get_tab_id() or ""
    chat = pseudo_tab.real_tab_id_from_pseudo(session) if session and pseudo_tab.is_pseudo_tab_id(session) else session
    return chat, session


def _host(url: str | None) -> str:
    return urllib.parse.urlsplit(url or "").netloc.lower()


def _remember(label: str, entry: dict[str, Any] | None) -> None:
    data = remembered()
    if entry is None:
        data.pop(label, None)
    else:
        data[label] = entry
    _TABS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _TABS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(_TABS_FILE)


FAIL_MEMORY_S = 10.0   # a connect that failed is not tried again at once: the same wait of 15 s again and again helps nobody
# Owner's values 2026-12-25: the machine is under load in its normal work, and right after RoCat starts its restored tabs
# answer slowly -- not hung (measured: 0-4 s each, one at a time, while a 3 s check in parallel called live tabs hung).
# A tab has TAB_ANSWER_S to answer; attaching, which waits for every tab, has that much per tab.
TAB_ANSWER_S = 20.0
LIST_TIMEOUT_S = 5.0
_failed: tuple[float, str] | None = None
_waiting_until = 0.0   # while a call waits out the pause after a failed attach (retry_note)


def _devtools_url() -> str:
    """The browser's DevTools address. RoCat asks for 127.0.0.1, but a browser started while the one before it still held
    that port (a restart, an update) gets it on [::1] only: she tries both, the IPv4 one first."""
    port = os.environ["CAROLINE_ROCAT_CDP_PORT"]
    for host, url_host in (("127.0.0.1", "127.0.0.1"), ("::1", "[::1]")):
        try:
            socket.create_connection((host, int(port)), timeout=1).close()
        except OSError:
            continue
        return f"http://{url_host}:{port}"
    return f"http://127.0.0.1:{port}"


def _devtools() -> tuple[str, dict[str, str]]:
    return os.environ["CAROLINE_ROCAT_CDP_PORT"], {"x-rocat-token": os.environ["CAROLINE_ROCAT_CDP_TOKEN"]}


async def _page_targets(http: Any) -> list[dict[str, Any]]:
    import aiohttp  # noqa: PLC0415

    port, _ = _devtools()
    async with http.get(f"{_devtools_url()}/json/list", timeout=aiohttp.ClientTimeout(total=LIST_TIMEOUT_S)) as resp:
        targets = await resp.json()
    return [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]


async def _browser_calls(http: Any, calls: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Browser-level DevTools commands over the browser's own socket (not Playwright: it waits for every tab).
    -> one result per call; a call the browser refused gives {"error": its message}."""
    import aiohttp  # noqa: PLC0415

    port, _ = _devtools()
    async with http.get(f"{_devtools_url()}/json/version", timeout=aiohttp.ClientTimeout(total=LIST_TIMEOUT_S)) as resp:
        url = (await resp.json())["webSocketDebuggerUrl"]
    out: list[dict[str, Any]] = []
    async with http.ws_connect(url, timeout=aiohttp.ClientWSTimeout(ws_close=LIST_TIMEOUT_S), max_msg_size=0) as ws:
        for number, (method, params) in enumerate(calls, 1):
            await ws.send_json({"id": number, "method": method, "params": params})
            async with asyncio.timeout(LIST_TIMEOUT_S):
                while (message := await ws.receive_json()).get("id") != number:
                    pass
            out.append({"error": message["error"].get("message", "refused")} if "error" in message else message.get("result", {}))
    return out


async def windows() -> list[dict[str, Any]]:
    """The windows of RoCat: id, state (normal, maximized, minimized, fullscreen), place and size, the tabs in each."""
    import aiohttp  # noqa: PLC0415

    async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
        targets = await _page_targets(http)
        found = await _browser_calls(http, [("Browser.getWindowForTarget", {"targetId": t["id"]}) for t in targets])
    out: dict[int, dict[str, Any]] = {}
    for target, got in zip(targets, found):
        if "windowId" not in got:
            continue   # a page that is not in a window of tabs (her own panel, a background page)
        bounds = got.get("bounds", {})
        window = out.setdefault(got["windowId"], {
            "window_id": got["windowId"], "state": bounds.get("windowState", "normal"),
            **{k: bounds[k] for k in ("left", "top", "width", "height") if k in bounds}, "tabs": []})
        window["tabs"].append({"id": target["id"], "title": target.get("title", ""), "url": target.get("url", "")})
    return list(out.values())


async def restore(window_id: int | None = None) -> list[dict[str, Any]]:
    """Brings a minimized window back (the one with `window_id`; every minimized one without it), as it was before it was
    minimized: "normal" on a minimized window shows it again, a maximized one stays maximized. -> the windows after it."""
    import aiohttp  # noqa: PLC0415

    before = await windows()
    if window_id is not None and all(w["window_id"] != window_id for w in before):
        raise ValueError(f"no window {window_id}: call rocat_window_state for the current ones")
    chosen = [w["window_id"] for w in before if w["state"] == "minimized" and window_id in (None, w["window_id"])]
    if chosen:
        async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
            done = await _browser_calls(http, [("Browser.setWindowBounds", {"windowId": i, "bounds": {"windowState": "normal"}})
                                               for i in chosen])
        refused = [r["error"] for r in done if "error" in r]
        if refused:
            raise RuntimeError("RoCat did not restore the window: " + "; ".join(refused))
        log_event("plugin:rocat-tabs", "window_restored", windows=chosen)
    return await windows()


async def _minimized(page: Page) -> bool:
    """The window that holds the tab is minimized."""
    target = await target_id(page)
    for window in await windows():
        if any(tab["id"] == target for tab in window["tabs"]):
            return window["state"] == "minimized"
    return False


async def connect_timeout_ms() -> float:
    """TAB_ANSWER_S for every tab of the browser (at least one): Playwright waits for each tab it meets."""
    import aiohttp  # noqa: PLC0415

    try:
        async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
            count = len(await _page_targets(http))
    except Exception:  # noqa: BLE001 -- the list is not there: the connect will say why
        count = 0
    return max(count, 1) * TAB_ANSWER_S * 1000


async def _hung_targets() -> list[dict[str, Any]]:
    """The tabs that do not answer DevTools within TAB_ANSWER_S: Playwright waits for every tab it meets."""
    import aiohttp  # noqa: PLC0415 -- only on the failure path

    out: list[dict[str, Any]] = []
    try:
        async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
            targets = await _page_targets(http)

            async def alive(target: dict[str, Any]) -> None:
                async def ask() -> None:
                    async with http.ws_connect(target["webSocketDebuggerUrl"]) as ws:
                        await ws.send_json({"id": 1, "method": "Runtime.evaluate", "params": {"expression": "1"}})
                        await ws.receive()
                try:
                    await asyncio.wait_for(ask(), TAB_ANSWER_S)
                except Exception:  # noqa: BLE001 -- no answer
                    out.append(target)

            await asyncio.gather(*(alive(t) for t in targets))
    except Exception:  # noqa: BLE001 -- the list itself is not there: nothing more to say
        pass
    return out


def _tab_text(target: dict[str, Any]) -> str:
    return f"{target.get('title') or target.get('url')} ({target.get('url', '')[:80]})"


async def _hung_tabs() -> list[str]:
    """Titles of the tabs that do not answer (see _hung_targets)."""
    return [_tab_text(t) for t in await _hung_targets()]


async def _wake(targets: list[dict[str, Any]]) -> None:
    """Owner's diagnosis 2026-12-28 (PLAN-AKINAKES-AGENTS 1b): a tab "hangs" because a tab not in front is throttled and
    frozen by default, not because it is broken. Page.setWebLifecycleState is answered by the browser itself, not by the
    tab's page, so it reaches a frozen tab too: the tab is woken and then answers like any other. Quick, in parallel."""
    import aiohttp  # noqa: PLC0415

    async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
        async def wake(target: dict[str, Any]) -> None:
            try:
                async with asyncio.timeout(LIST_TIMEOUT_S):
                    async with http.ws_connect(target["webSocketDebuggerUrl"]) as ws:
                        await ws.send_json({"id": 1, "method": "Page.setWebLifecycleState", "params": {"state": "active"}})
                        await ws.receive()
            except Exception:  # noqa: BLE001 -- the next check says whether it answers
                pass

        await asyncio.gather(*(wake(t) for t in targets if t.get("webSocketDebuggerUrl")))
    log_event("plugin:appbrowser", "rocat_tabs_woken", count=len(targets), urls=[t.get("url", "")[:80] for t in targets])


async def _wake_all() -> None:
    """Every tab is woken before an attach (owner's diagnosis 2026-12-28): Playwright waits for each tab it meets, and a
    frozen one behind others would hold the attach up to TAB_ANSWER_S and look hung. Waking is the browser's own answer,
    so no page of the person's is asked anything; Chromium freezes them again later in its own time."""
    import aiohttp  # noqa: PLC0415

    try:
        async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
            targets = await _page_targets(http)
        await _wake(targets)
    except Exception:  # noqa: BLE001 -- the list is not there: the attach will say why
        pass


async def _reopen_hung_tabs(hung: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """PLAN-AKINAKES-AGENTS 1b (2026-12-28): one hung tab kept her from the whole browser and she gave up. The way that
    worked by hand: close it, open the same address again. Owner's word 2026-12-28: the person's own hung tabs too, not
    only hers (in the log it was mostly his: SNC Arbiter, Claude, ChatGPT). A tab of hers keeps its label.
    -> the hung tabs that could not be reopened."""
    import aiohttp  # noqa: PLC0415

    if not hung:
        return hung
    hers = {e.get("target"): label for label, e in remembered().items() if isinstance(e, dict) and e.get("target")}
    try:
        async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
            calls: list[tuple[str, dict[str, Any]]] = []
            for t in hung:
                calls.append(("Target.closeTarget", {"targetId": t["id"]}))
                calls.append(("Target.createTarget", {"url": t.get("url") or "about:blank", "background": True}))
            done = await _browser_calls(http, calls)
        created = [r.get("targetId") if isinstance(r, dict) else None for r in done[1::2]]
        for t, new in zip(hung, created):
            label = hers.get(t["id"])
            if label and new:
                _remember(label, {**remembered().get(label, {}), "target": new})
        log_event("plugin:appbrowser", "rocat_hung_tabs_reopened", labels=[hers.get(t["id"]) for t in hung],
                  urls=[t.get("url", "")[:100] for t in hung])
    except Exception as exc:  # noqa: BLE001 -- the browser would not: the caller reports the tabs as before
        log_event("plugin:appbrowser", "rocat_hung_tabs_reopen_failed", error=str(exc)[:200])
        return hung
    return [t for t, new in zip(hung, created) if not new]


def forget() -> None:
    """The connection made through a driver that is gone: the next call attaches again."""
    global _browser, _browser_session
    _browser = _browser_session = None
    _awake.clear()


async def browser(playwright: Any) -> Any:
    global _browser, _browser_session, _failed, _waiting_until
    async with _lock:
        if _browser is None or not _browser.is_connected():
            if _failed and time.monotonic() - _failed[0] < FAIL_MEMORY_S:
                # Owner's word 2026-12-28 (PLAN-AKINAKES-AGENTS 1b): the pause after a failed attach stays, but a call in
                # it must not come back with the same refusal at once -- that read as "cannot", and she gave up. The call
                # waits out the pause (her turn is shown working all the while) and then really tries again.
                wait = FAIL_MEMORY_S - (time.monotonic() - _failed[0])
                log_event("plugin:appbrowser", "rocat_attach_waits_out_pause", wait_s=round(wait, 1))
                _waiting_until = time.monotonic() + max(0.0, wait)
                try:
                    await asyncio.sleep(max(0.0, wait))
                finally:
                    _waiting_until = 0.0
            # no_defaults: nothing of Playwright's (downloads, emulation) is put on the person's own tabs.
            async def attach() -> Any:
                from app.plugins import _cdp_relay  # noqa: PLC0415 -- by way of the relay: no page of the person's is stopped

                headers = _devtools()[1]
                return await playwright.chromium.connect_over_cdp(
                    await _cdp_relay.endpoint(_devtools_url, headers),
                    headers=headers, no_defaults=True, timeout=await connect_timeout_ms())

            await _wake_all()
            try:
                try:
                    _browser = await attach()
                except Exception:
                    # a tab that does not answer is woken first (a tab behind others is frozen, not broken); only one
                    # that is still silent then is closed and opened again; then one more try (PLAN-AKINAKES-AGENTS 1b)
                    hung_now = await _hung_targets()
                    if not hung_now:
                        raise
                    await _wake(hung_now)
                    still = await _hung_targets()
                    if still and len(await _reopen_hung_tabs(still)) == len(still):
                        raise
                    _browser = await attach()
            except Exception as exc:
                hung = [_tab_text(t) for t in await _hung_targets()]
                why = ("RoCat is busy: these tabs did not answer in time (still loading or hung), so I cannot attach to the browser yet: "
                       + "; ".join(hung)) if hung else f"RoCat did not let me attach: {exc}"
                why += ((" -- the silent tabs were already woken, and those still silent closed and opened again." if hung else "") + " This is temporary, not a refusal: "
                        f"call again in {int(FAIL_MEMORY_S)} s or more and carry the task on; do not give it up.")
                _failed = (time.monotonic(), why)
                log_event("plugin:appbrowser", "rocat_attach_failed", hung=hung)
                raise RuntimeError(why) from exc
            _failed = None
            _browser_session = await _browser.new_browser_cdp_session()
            _awake.clear()
            for context in _browser.contexts:
                for page in context.pages:
                    _leave_dialogs_to_the_person(page)
                context.on("page", _leave_dialogs_to_the_person)
        return _browser


def _leave_dialogs_to_the_person(page: Page) -> None:
    """Attached over DevTools she is told of every alert / confirm / prompt of every tab, and Playwright dismisses those
    nobody listens to: on the person's own tabs a confirm() then answered "no" before it was seen (the mail page's
    "Delete for good?" did nothing). With a listener here a dialog of the person's tab stays on the screen for the person
    to answer; one of her own tabs is dismissed as before, so no step of hers waits on a dialog nobody sees."""
    async def on_dialog(dialog: Any) -> None:
        if page in _hers:
            try:
                await dialog.dismiss()
            except Exception:  # noqa: BLE001 -- answered or gone meanwhile
                pass

    page.on("dialog", lambda dialog: asyncio.ensure_future(on_dialog(dialog)))


async def _target_info(page: Page) -> dict[str, Any]:
    session = await page.context.new_cdp_session(page)
    try:
        return (await session.send("Target.getTargetInfo"))["targetInfo"]
    finally:
        await session.detach()


async def target_id(page: Page) -> str:
    return (await _target_info(page))["targetId"]


# Her own accounts (her WhatsApp, her Messenger) are signed in apart from the person's: RoCat keeps each in a profile of
# its own ("rocat-account:<label>", owner's word 2026-12-31). A tab of the person's profile showed his WhatsApp as hers.
ACCOUNT_LABELS = frozenset({"whatsapp_self", "messenger_self"})


def account_context(label: str) -> str | None:
    return f"rocat-account:{label}" if label in ACCOUNT_LABELS else None


OUT_OF_SIGHT = {"left": -20000, "top": -20000, "width": 1366, "height": 900}   # not -32000: Windows puts the minimized there
IN_SIGHT = {"left": 80, "top": 60, "width": 1366, "height": 900}
_profiles: dict[str, str] = {}   # her account -> the id of its profile in this run of the browser (a new one at every start)
_in_sight: set[str] = set()      # the accounts whose window is on the screen now: a sign-in, or asked for


async def _profile_of(label: str) -> str:
    """The id the account's profile has in this run of the browser. Only a page of it can tell: an empty one without a
    window is made for the question, and it is gone with this connection."""
    import aiohttp  # noqa: PLC0415

    if label not in _profiles:
        async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
            made, found = await _browser_calls(http, [
                ("Target.createTarget", {"url": "about:blank", "hidden": True, "browserContextId": account_context(label)}),
                ("Target.getTargets", {"filter": [{"type": "page"}, {"type": "other"}]})])
        ids = [t.get("browserContextId") for t in found.get("targetInfos", []) if t["targetId"] == made.get("targetId")]
        if not ids or not ids[0]:
            raise RuntimeError(f"RoCat did not name the profile of {label}: {made.get('error', 'no such page')}")
        _profiles[label] = ids[0]
    return _profiles[label]


async def _place_account(label: str, in_sight: bool) -> None:
    """Every window of the account's profile goes outside the screen and off the taskbar, or back on both."""
    import aiohttp  # noqa: PLC0415

    (_in_sight.add if in_sight else _in_sight.discard)(label)
    profile = await _profile_of(label)
    bounds = IN_SIGHT if in_sight else OUT_OF_SIGHT
    if sys.platform == "win32" and not in_sight:
        await asyncio.to_thread(_unminimize_unlisted)
    async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
        found, processes = await _browser_calls(http, [("Target.getTargets", {}), ("SystemInfo.getProcessInfo", {})])
        pages = [t["targetId"] for t in found.get("targetInfos", []) if t["type"] == "page" and t.get("browserContextId") == profile]
        got = await _browser_calls(http, [("Browser.getWindowForTarget", {"targetId": t}) for t in pages]) if pages else []
        moves = {}
        for window in got:
            now = window.get("bounds", {})
            away = now.get("left", 0) <= OUT_OF_SIGHT["left"] // 2
            if "windowId" in window and (now.get("windowState", "normal") != "normal" or away == in_sight):
                moves[window["windowId"]] = now.get("windowState", "normal")
        calls: list[tuple[str, dict[str, Any]]] = []
        for window_id, state in moves.items():
            if state != "normal":   # a place can be given only to a window in its normal state
                calls.append(("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}}))
            calls.append(("Browser.setWindowBounds", {"windowId": window_id, "bounds": bounds}))
        if calls:
            await _browser_calls(http, calls)
            log_event("plugin:appbrowser", "rocat_account_window", label=label, in_sight=in_sight, windows=len(moves))
    if sys.platform == "win32" and got:
        pid = next((p["id"] for p in processes.get("processInfo", []) if p.get("type") == "browser"), 0)
        await asyncio.to_thread(_taskbar, pid)


_unlisted: set[int] = set()   # the windows taken off the taskbar


def _unminimize_unlisted() -> None:
    """Win+D minimizes her window too, and then it is not drawn. The browser's own way back makes the window active: what
    the person types would go into it. This one does not."""
    import ctypes  # noqa: PLC0415

    user32, show_no_activate = ctypes.windll.user32, 4
    for hwnd in list(_unlisted):
        if not user32.IsWindow(hwnd):
            _unlisted.discard(hwnd)
        elif user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, show_no_activate)


def _taskbar(pid: int) -> None:
    """The browser's windows that stand outside the screen leave the taskbar and Alt+Tab and never become the active one (the
    person's typing stays where it is); one that is back on the screen is an ordinary window again."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    user32 = ctypes.windll.user32
    ex_style, unlisted, app_window, hide, show_inactive = -20, 0x80 | 0x08000000, 0x40000, 0, 8   # tool window, no activation
    windows_: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd: int, _: int) -> bool:
        owner, name, rect = wintypes.DWORD(), ctypes.create_unicode_buffer(64), wintypes.RECT()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd) and user32.GetWindowTextLengthW(hwnd):
            user32.GetClassNameW(hwnd, name, 64)
            if name.value.startswith("Chrome_WidgetWin"):
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                windows_.append((hwnd, rect.left))
        return True

    user32.EnumWindows(each, 0)
    for hwnd, left in windows_:
        style = user32.GetWindowLongW(hwnd, ex_style)
        away = left <= OUT_OF_SIGHT["left"] // 2
        if away:
            _unlisted.add(hwnd)   # also one from before a restart of her backend
        # Hidden for a moment, an active window also hands the keyboard back to the window before it.
        if away and (style & unlisted != unlisted or user32.GetForegroundWindow() == hwnd):
            wanted = (style | unlisted) & ~app_window
        elif not away and hwnd in _unlisted:
            wanted = style & ~unlisted
            _unlisted.discard(hwnd)
        else:
            continue
        user32.ShowWindow(hwnd, hide)   # the taskbar looks at the style only when a window is shown
        user32.SetWindowLongW(hwnd, ex_style, wanted)
        user32.ShowWindow(hwnd, show_inactive)


async def _accounts_out_of_sight() -> None:
    """The windows nobody asked to see: RoCat restores them at its start on the screen, before she opens anything."""
    for label in sorted(ACCOUNT_LABELS & remembered().keys() - _in_sight):
        try:
            await _place_account(label, in_sight=False)
        except Exception as exc:  # noqa: BLE001 -- the browser is not there right now: the next round looks again
            log_event("plugin:appbrowser", "rocat_account_window_failed", label=label, error=str(exc)[:200])


async def _fits(label: str, page: Page) -> bool:
    """A tab of the label's own profile: an account of hers only in its profile, anything else never in one of them."""
    context = (await _target_info(page)).get("browserContextId", "")
    entries = remembered()
    if account_context(label):
        own = _profiles.get(label) or (entries.get(label) or {}).get("context")
        return bool(own) and context == own
    accounts = {e.get("context") for name, e in entries.items() if name in ACCOUNT_LABELS and isinstance(e, dict)}
    accounts |= set(_profiles.values())
    return context not in accounts


async def _page_of(context: Any, wanted: str) -> Page | None:
    for page in list(context.pages):
        try:
            if not page.is_closed() and await target_id(page) == wanted:
                return page
        except Exception:  # noqa: BLE001 -- a tab the person is closing right now
            continue
    return None


async def keep_drawn(page: Page) -> None:
    if page in _awake:
        return
    session = await page.context.new_cdp_session(page)

    async def ack(event: dict[str, Any]) -> None:
        await asyncio.sleep(ACK_DELAY_S)
        try:
            await session.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
        except Exception:  # noqa: BLE001 -- the tab is gone
            pass

    session.on("Page.screencastFrame", lambda event: asyncio.ensure_future(ack(event)))
    # A tab she works in is kept alive the way RoCat keeps the Ferret and Ilion tabs (FerretKeepAlive): focus emulation
    # holds it "visible" for its page (the same capture hold, stay_hidden=false), so its timers are not throttled; and it
    # is taken out of the frozen state it may have been put in behind other tabs.
    try:
        await session.send("Page.setWebLifecycleState", {"state": "active"})
    except Exception:  # noqa: BLE001 -- not in a lifecycle state to set (a prerender): nothing to wake
        pass
    await session.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
    await session.send("Page.startScreencast", {"format": "jpeg", "quality": 1, "maxWidth": 64, "maxHeight": 64})
    _awake[page] = session
    page.once("close", lambda _page: _awake.pop(page, None))


async def goto(page: Page, url: str) -> None:
    """Opens an address and waits for the page to be there, not for its "load" event: a single-page app like Play Console
    never settles within 30 s, and the timeout was reported as "cannot open" (PLAN-AKINAKES-AGENTS 1b, 2026-12-28, live:
    she gave up on a page that was open and fine). A timeout with the page on its way to the address is not a failure."""
    from playwright.async_api import TimeoutError as PlaywrightTimeout  # noqa: PLC0415

    try:
        await page.goto(url, wait_until="domcontentloaded")
    except PlaywrightTimeout:
        if not page.url or page.url == "about:blank":
            raise
        log_event("plugin:appbrowser", "goto_timeout_tolerated", url=url[:120], now_at=page.url[:120])


async def open_tab(playwright: Any, label: str, url: str | None, in_sight: bool = False) -> Page:
    """The label's tab: the one it had, one already showing its address, or a new one behind the person's tab.
    `in_sight` is for an account of hers: its window is made on the screen, not outside it."""
    connected = await browser(playwright)
    if account_context(label):
        await _profile_of(label)   # known first: the tab RoCat restored at its start is found by it, not opened once more
    context = connected.contexts[0]
    entry = remembered().get(label) or {}
    page = await _page_of(context, entry.get("target", "")) if entry.get("target") else None
    if page is not None and not await _fits(label, page):
        page = None
    if page is None and entry.get("url", "").startswith(("http://", "https://")):
        # RoCat was restarted and restored its tabs: theirs are new targets with the old addresses.
        for candidate in [p for p in context.pages if not p.is_closed() and p.url == entry["url"]]:
            if await _fits(label, candidate):
                page = candidate
                break
    if page is None and not entry and _host(url) and not account_context(label):
        # A new name for work on a site she already has a tab of in this chat: that tab, not one more. She used to open a
        # tab per new label and leave the old ones (2026-12-25, live: play-console-1 ... -5 side by side, and again after
        # a switch of the account that answers).
        page = await _own_tab_on(context, _host(url))
        if page is not None and not await _fits(label, page):
            page = None   # her own account's tab on the same site is not the person's
        if page is not None:
            log_event("plugin:appbrowser", "rocat_tab_reused", label=label, host=_host(url))
    if page is None:
        wanted = url or entry.get("url") or "about:blank"
        params: dict[str, Any] = {"url": wanted, "background": True}
        if account_context(label):
            params["browserContextId"] = account_context(label)
        try:
            placed = {**params, **(IN_SIGHT if in_sight else OUT_OF_SIGHT)} if account_context(label) else params
            created = (await _browser_session.send("Target.createTarget", placed))["targetId"]
        except Exception as exc:  # noqa: BLE001
            if "only be set for new windows" not in str(exc):
                raise
            created = (await _browser_session.send("Target.createTarget", params))["targetId"]   # a tab of the window it has
        for _ in range(100):
            page = await _page_of(context, created)
            if page is not None:
                break
            await asyncio.sleep(0.1)
        if page is None:
            raise RuntimeError(f"RoCat opened no tab for {label}")
    elif url:
        await goto(page, url)
    _hers.add(page)
    await keep_drawn(page)
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:  # noqa: BLE001 -- a slow site: the tab is there all the same
        pass
    await note(label, page)
    if account_context(label):
        await _place_account(label, in_sight)
    log_event("plugin:appbrowser", "rocat_tab", label=label)
    return page


async def _own_tab_on(context: Any, host: str) -> Page | None:
    chat, _session = _owner()
    for entry in remembered().values():
        if isinstance(entry, dict) and entry.get("chat") == chat and _host(entry.get("url")) == host and entry.get("target"):
            page = await _page_of(context, entry["target"])
            if page is not None:
                return page
    return None


async def note(label: str, page: Page) -> None:
    chat, session = _owner()
    info = await _target_info(page)
    target = info["targetId"]
    shown = any(isinstance(e, dict) and e.get("target") == target and e.get("shown") for e in remembered().values())
    _remember(label, {"target": target, "url": page.url, "chat": chat, "session": session, "used": time.time(), "shown": shown,
                      "context": info.get("browserContextId", "")})


async def show(page: Page) -> None:
    """Bring the tab to the person: in front of its window, the window out of the tray or the taskbar."""
    target = await target_id(page)
    for label, entry in remembered().items():
        if isinstance(entry, dict) and entry.get("target") == target and not entry.get("shown"):
            _remember(label, {**entry, "shown": True})   # a tab she put in front of the person is his now: never closed for him
        if isinstance(entry, dict) and entry.get("target") == target and account_context(label):
            await _place_account(label, in_sight=True)
    window_id = (await _browser_session.send("Browser.getWindowForTarget", {"targetId": target}))["windowId"]
    bounds = (await _browser_session.send("Browser.getWindowBounds", {"windowId": window_id}))["bounds"]
    if bounds.get("windowState") == "minimized":
        await _browser_session.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}})
    await page.bring_to_front()


async def put_away(label: str) -> None:
    """The window of an account of hers leaves the screen (signed in, or looked at enough); any other label is a tab."""
    if account_context(label):
        await _place_account(label, in_sight=False)


async def in_front(page: Page) -> bool:
    """The tab is the one its window shows and the window is not minimized or wholly covered."""
    session = _awake.get(page)
    if session is None:
        return await page.evaluate("document.visibilityState") == "visible"
    # With the screencast and the emulation on, every tab of hers calls itself visible: both are lifted to ask.
    await session.send("Page.stopScreencast")
    await session.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
    try:
        await asyncio.sleep(0.3)
        return await page.evaluate("document.visibilityState") == "visible"
    finally:
        _awake.pop(page, None)
        await session.detach()
        await keep_drawn(page)


async def close(label: str, page: Page) -> None:
    _awake.pop(page, None)
    _remember(label, None)
    if not page.is_closed():
        try:
            target = await target_id(page)
        except Exception:  # noqa: BLE001 -- closing anyway
            target = ""
        for other, entry in remembered().items():
            if target and isinstance(entry, dict) and entry.get("target") == target:
                _remember(other, None)   # every name of the same tab goes with it
        await page.close()


async def close_session_tabs(playwright: Any, session: str) -> list[str]:
    """At the end of a task: the tabs this session worked in are closed (2026-12-25, owner: «в конце задачи закрывать»).
    Not one she showed to the person, not one another session of hers used last. -> the labels closed."""
    mine = {label: e for label, e in remembered().items() if isinstance(e, dict) and e.get("session") == session and not e.get("shown")}
    if not mine:
        return []
    context = (await browser(playwright)).contexts[0]
    closed: list[str] = []
    for label, entry in mine.items():
        page = await _page_of(context, entry.get("target", "")) if entry.get("target") else None
        if page is not None:
            await close(label, page)
        else:
            _remember(label, None)
        closed.append(label)
    if closed:
        log_event("plugin:appbrowser", "rocat_tabs_closed_at_task_end", session=session, labels=closed)
    return closed


async def screenshot(page: Page, clip: dict[str, int] | None, max_width: int | None) -> str:
    """A tab has no viewport of Playwright's to shrink: the capture itself is scaled. A tab in a minimized window is not
    drawn and its capture hangs: the window is to be restored first (rocat_window_restore), the owner's order 2026-12-26."""
    if await _minimized(page):
        raise RuntimeError("The RoCat window that holds this tab is minimized: a screenshot of it hangs. "
                           "Restore it first with rocat_window_restore, then take the screenshot again.")
    if clip is None:
        width, height, x, y = await page.evaluate("[innerWidth, innerHeight, scrollX, scrollY]")
    else:
        width, height = clip["width"], clip["height"]
        x, y = (await page.evaluate("[scrollX, scrollY]"))
        x, y = x + clip["x"], y + clip["y"]
    scale = max_width / width if clip is None and max_width and width > max_width else 1
    session = await page.context.new_cdp_session(page)
    try:
        ratio = await page.evaluate("devicePixelRatio")
        shot = await asyncio.wait_for(session.send("Page.captureScreenshot", {
            "format": "png", "clip": {"x": x, "y": y, "width": width, "height": height, "scale": scale / ratio}}), 20)
    finally:
        await session.detach()
    return shot["data"]


async def download(page: Page, click: Any, folder: Path) -> tuple[Path, str]:
    """Click and wait for the file in a folder of its own. -> (the file, the name the site gave it)."""
    session = await page.context.new_cdp_session(page)
    done: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    names: list[str] = []
    session.on("Page.downloadWillBegin", lambda e: names.append(e.get("suggestedFilename") or "download"))
    session.on("Page.downloadProgress",
               lambda e: e["state"] != "inProgress" and not done.done() and done.set_result(e["state"]))
    try:
        await session.send("Page.enable")
        await session.send("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(folder)})
        await click()
        state = await asyncio.wait_for(done, 120)
    finally:
        try:
            await session.send("Page.setDownloadBehavior", {"behavior": "default"})
            await session.detach()
        except Exception:  # noqa: BLE001
            pass
    files = [f for f in folder.iterdir() if f.is_file()]
    if state != "completed" or not files:
        raise RuntimeError(f"the download ended as {state}")
    return files[0], names[0] if names else files[0].name


async def sign_out(context: Any, url: str) -> None:
    """Sign the label's site out: its cookies and stored data leave the profile."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return
    for domain in {cookie["domain"] for cookie in await context.cookies([url])}:
        await context.clear_cookies(domain=domain)
    page = await context.new_page() if not context.pages else context.pages[0]
    session = await context.new_cdp_session(page)
    try:
        await session.send("Storage.clearDataForOrigin", {"origin": f"{parts.scheme}://{parts.netloc}", "storageTypes": "all"})
    finally:
        await session.detach()


# The watch over RoCat's own pages (the owner, 2026-12-30: «Это должно быть СРОЧНО найдено и исправлено», «предотвратить в коде»).
# A picture opened from her chat made a new tab while her Playwright was attached to the browser, and the whole chrome://caroline
# process stood still behind it ("Debugger paused in another tab"): her panel took no input, the agents' page and the mail page did
# not answer, and neither the closed tab nor a gone Playwright let them go. What did, live: Debugger.resume and
# Runtime.runIfWaitingForDebugger for a page held so, and for one still standing, its renderer crashed (Page.crash) and the page
# loaded again. A held page still answers DevTools itself (its nested loop does), so the sign is that no timer of it fires.
# The owner's values, 2026-12-30.
WATCH_EVERY_S = 10.0          # how often her pages are looked at
STUCK_AFTER_S = TAB_ANSWER_S  # a page whose timer has not fired in this time stands (the owner's time for a tab to answer)
RELOAD_AFTER_S = 2.0          # after a crash, the wait before the page is loaded again
RELOAD_TRIES = 3
_OWN_PAGES = ("chrome://caroline", "chrome://mail")


async def _page_calls(http: Any, target: dict[str, Any], calls: list[tuple[str, dict[str, Any]]], timeout: float) -> bool:
    """DevTools commands to one page over a socket of its own; -> whether the last one was answered in time."""
    try:
        async with asyncio.timeout(timeout):
            async with http.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                for number, (method, params) in enumerate(calls, 1):
                    await ws.send_json({"id": number, "method": method, "params": params})
                while (await ws.receive_json()).get("id") != len(calls):
                    pass
        return True
    except Exception:  # noqa: BLE001 -- no answer, a closed socket, a page gone: not running
        return False


async def _runs(http: Any, target: dict[str, Any]) -> bool:
    """Whether the page runs its own tasks: a timer of 0 ms fires. A page Chromium froze behind others is made active first
    (the browser answers that itself), so a frozen page is not taken for a stuck one."""
    return await _page_calls(http, target, [
        ("Page.setWebLifecycleState", {"state": "active"}),
        ("Runtime.evaluate", {"expression": "new Promise(r => setTimeout(() => r(1), 0))", "awaitPromise": True}),
    ], STUCK_AFTER_S)


_resumed: set[str] = set()   # pages a resume let go: one that stands again is held by something that pauses it anew


async def _free(http: Any, target: dict[str, Any]) -> str:
    """Lets a standing page go: resumed first; one that still stands, or stands again after a resume, has its renderer crashed
    and is loaded again. -> what helped."""
    url = target.get("url", "")[:80]
    if target.get("id") not in _resumed:
        await _page_calls(http, target, [("Debugger.enable", {}), ("Debugger.resume", {}), ("Runtime.runIfWaitingForDebugger", {}),
                                         ("Debugger.disable", {})], LIST_TIMEOUT_S)
        if await _runs(http, target):
            _resumed.add(target.get("id"))
            log_event("plugin:appbrowser", "rocat_page_freed", url=url, by="resume")
            return "resume"
    _resumed.discard(target.get("id"))
    await _page_calls(http, target, [("Page.crash", {})], LIST_TIMEOUT_S)
    runs = False
    for _ in range(RELOAD_TRIES):
        await asyncio.sleep(RELOAD_AFTER_S)   # a reload sent while the renderer is still going down is lost (live: 2 s after it worked)
        await _page_calls(http, target, [("Page.reload", {})], LIST_TIMEOUT_S)
        if runs := await _runs(http, target):
            break
    log_event("plugin:appbrowser", "rocat_page_freed", url=url, by="crash_reload", runs=runs)
    return "crash_reload"


async def watch_own_pages() -> None:
    """Runs while she is hosted by RoCat (started with the backend): every WATCH_EVERY_S her pages are looked at, and one that
    stands (STUCK_AFTER_S) is let go (_free)."""
    if not active():
        return
    import aiohttp  # noqa: PLC0415

    await _accounts_out_of_sight()
    while True:
        await asyncio.sleep(WATCH_EVERY_S)
        await _accounts_out_of_sight()
        try:
            async with aiohttp.ClientSession(headers=_devtools()[1]) as http:
                own = [t for t in await _page_targets(http) if t.get("url", "").startswith(_OWN_PAGES)]
                running = await asyncio.gather(*(_runs(http, t) for t in own))
                for target, ok in zip(own, running):
                    if not ok:
                        log_event("plugin:appbrowser", "rocat_page_stands", url=target.get("url", "")[:80])
                        await _free(http, target)
        except Exception as exc:  # noqa: BLE001 -- the browser is not there right now (a restart): the next round looks again
            log_event("plugin:appbrowser", "rocat_watch_round_failed", error=str(exc)[:200])
