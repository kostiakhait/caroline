"""Signed in to SquirrelWisdom with a session the host hands us, not with a password.

Inside a Xopek desktop the user already signed in on navlink.net; the desktop manager passes the Camerlengo v2 session in
CAROLINE_SW_USER / CAROLINE_SW_SESSION. In that mode there is no password anywhere: load_credentials() (sw_api.py) reports
the user with an empty password, and the two functions that turn credentials into a session (sw_api.mint_v2_session,
notes_api.verify_password) hand back this session when they are called with that empty password. Every caller of those
stays unchanged.

The session stays valid while it is used, and it is also refreshed by user:refreshSession every REFRESH_INTERVAL_S. When
Camerlengo rejects it (the password was changed, the session was ended) the mode is left: load_credentials() then falls back
to the credentials file, or to "not logged in", and the usual login window opens. The session itself is never written to disk.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from app.logging_setup import log_event

REFRESH_INTERVAL_S = 30 * 60
RETRY_AFTER_NETWORK_ERROR_S = 5 * 60

# Where "this process left the mode" is remembered: local to the container, so a backend restarted by the supervisor does not
# re-enter a mode that was already left (the env still holds the old session), and a new container starts clean.
from app.workspace_dir import private_temp_dir

_LEFT_MARKER = Path(private_temp_dir()) / "caroline-external-session-left"

_user: str | None = None
_session: str | None = None
_active = False
# The session came from the RoCat that hosts her (its account), not from the environment: a refused one is asked for anew.
_from_rocat = False
_acquiring = False
_refreshing = False


def _load_from_env() -> None:
    global _user, _session, _active
    user = (os.environ.get("CAROLINE_SW_USER") or "").strip().lower()
    session = (os.environ.get("CAROLINE_SW_SESSION") or "").strip()
    _user, _session = user or None, session or None
    _active = bool(user and session and not _LEFT_MARKER.exists())
    if _active:
        log_event("engine", "external_session_active", email=user)


_load_from_env()


def active() -> bool:
    return _active


def user() -> str | None:
    return _user if _active else None


def session() -> str | None:
    return _session if _active else None


def matches(email: str) -> bool:
    """True when `email` is the user this mode signs in as."""
    return _active and bool(_user) and (email or "").strip().lower() == _user


def leave(reason: str) -> None:
    """Back to the credentials file (or to "not logged in")."""
    global _active
    if not _active:
        return
    _active = False
    try:
        _LEFT_MARKER.write_text(reason[:200], encoding="utf-8")
    except OSError:
        pass
    log_event("engine", "external_session_left", reason=reason[:200])


def _is_rejection(envelope: dict) -> bool:
    """Camerlengo says the session is not valid (as opposed to being unreachable or erroring for another reason)."""
    reason = str(envelope.get(".reason") or "").lower()
    return envelope.get(".status") != "ok" and "session" in reason


async def refresh_once() -> bool:
    """One user:refreshSession. False when the session was rejected (and the mode left); True otherwise, including when
    Camerlengo could not be reached, because an unreachable server says nothing about the session."""
    if not _active:
        return False
    from app.plugins.sw_api import _post_json
    try:
        envelope = await _post_json({"command": "user:refreshSession", "session": _session})
    except Exception as exc:  # noqa: BLE001 -- network trouble, retried later
        log_event("engine", "external_session_refresh_unreachable", error=str(exc)[:200])
        return True
    if envelope.get(".status") == "ok":
        return True
    if _is_rejection(envelope):
        if _from_rocat:
            # RoCat's account is still signed in there: its daemon signs in again and hands over a new session
            return await acquire_from_rocat(fresh=True)
        leave(str(envelope.get(".reason")))
        return False
    log_event("engine", "external_session_refresh_error", reason=str(envelope.get(".reason"))[:200])
    return True


async def run_refresh_forever() -> None:
    """Started at backend startup (and when RoCat's account is taken later): checks the session right away, then keeps it
    alive. Hosted by RoCat with no sign-in of her own, she first takes the session of RoCat's account."""
    global _refreshing
    if _refreshing:
        return
    if not _active and not await acquire_from_rocat():
        return
    _refreshing = True
    try:
        delay = 0.0
        while _active:
            await asyncio.sleep(delay)
            if not _active:
                break
            ok = await refresh_once()
            if not ok:
                break
            delay = REFRESH_INTERVAL_S
    finally:
        _refreshing = False
    log_event("engine", "external_session_refresh_stopped")


# --- RoCat: one sign-in for the browser and for her ---------------------------------------------------------------------
# Hosted by RoCat (CAROLINE_ROCAT_CONTROL, _TOKEN) she has no login window of her own to need: rocatd gives the session of
# the account RoCat is signed in with (GET /caroline/account, ?fresh=1 when the server refused the one given before). Taken
# only when she has no sign-in of her own (no credentials file: sw_api.load_credentials calls want_rocat_account) and the
# person did not sign her out.


def _rocat_control() -> tuple[str, str] | None:
    control, token = os.environ.get("CAROLINE_ROCAT_CONTROL"), os.environ.get("CAROLINE_ROCAT_CONTROL_TOKEN")
    return (control, token) if control and token else None


def _signed_out_here() -> bool:
    try:
        return _LEFT_MARKER.read_text(encoding="utf-8").startswith("signed out")
    except OSError:
        return False


def _ask_rocat(control: str, token: str, fresh: bool) -> tuple[int, dict]:
    url = f"http://{control}/caroline/account" + ("?fresh=1" if fresh else "")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never through her proxy
    try:
        with opener.open(urllib.request.Request(url, headers={"X-RoCat-Token": token})) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}


async def acquire_from_rocat(fresh: bool = False) -> bool:
    """Signs her in with the session of RoCat's account. False when she is not hosted, the person signed her out, RoCat is
    not signed in or its daemon could not be asked."""
    global _user, _session, _active, _from_rocat
    ctl = _rocat_control()
    if not ctl or _signed_out_here():
        return False
    from app.plugins.sw_api import CREDENTIALS_PATH
    if not _from_rocat and CREDENTIALS_PATH.exists():
        return False  # her own sign-in stays hers
    try:
        code, data = await asyncio.to_thread(_ask_rocat, ctl[0], ctl[1], fresh)
    except Exception as exc:  # noqa: BLE001 -- the daemon is restarting; asked again at the next need
        log_event("engine", "external_session_rocat_unreachable", error=str(exc)[:200])
        return False
    email = str(data.get("email") or "").strip().lower()
    session = str(data.get("session") or "").strip()
    if code != 200 or not email or not session:
        if _from_rocat:
            _active = False
        log_event("engine", "external_session_rocat_none", status=code)
        return False
    _user, _session, _active, _from_rocat = email, session, True, True
    log_event("engine", "external_session_from_rocat", email=email, fresh=fresh)
    return True


def want_rocat_account() -> None:
    """She found no sign-in: take RoCat's account in the background (the next look finds her signed in)."""
    global _acquiring
    if _active or _acquiring or not _rocat_control() or _signed_out_here():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _acquiring = True

    async def take() -> None:
        global _acquiring
        try:
            if await acquire_from_rocat():
                loop.create_task(run_refresh_forever())
        finally:
            _acquiring = False

    loop.create_task(take())


def on_session_error(session_token: str | None) -> None:
    """A call made with the session failed as an invalid session: find out now whether it is really gone, rather than at
    the next scheduled refresh."""
    if _active and session_token and session_token == _session:
        try:
            asyncio.get_running_loop().create_task(refresh_once())
        except RuntimeError:
            pass
