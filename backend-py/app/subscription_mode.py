"""Resolves which "chat source" a turn uses for the Claude Agent SDK.

Per explicit instruction (2026-09-10): Claude is ONLY ever reached through
the user's own subscription -- own-Anthropic OAuth (`claude` CLI login),
or a manually-pasted own-Anthropic API key. The SquirrelWisdom proxy is no
longer a Claude backend at all (it stays a client for Notes/email/ratatosk/
voice/consult -- those hit SW's own services, not the Agent SDK). There is
no cross-source fallback anymore: if the user's own quota is exhausted the
tab just shows "limited" and keeps retrying.

Also here: Options.env construction, SW wallet status (for the auxiliary
ai:* services), and top-up checkout.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any, Literal

# edition:cut claude sdk binary path
import claude_agent_sdk
# edition:end
import httpx

# Our own subprocess spawns run under pythonw.exe, which has NO console of
# its own -- Windows auto-allocates a brand-new console window for any
# console-subsystem child (claude.exe included) unless this flag is passed
# explicitly. Confirmed live (2026-09-09): without it, every _run_loop()
# restart (dehydration forces one after EVERY turn, across every open tab)
# flashed a visible console window open-then-closed for this exact "claude
# auth status" call. getattr(..., 0) keeps this a no-op on non-Windows.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

from app.http_tls import ssl_context
from app.account_state import CachedAsyncValue
from app.logging_setup import log_event
from app.plugins.notes_api import load_credentials, verify_password
from app.plugins.sw_api import API_URL, mint_v2_session
from app import sw_reach
from app.workspace_dir import WORKSPACE_DIR

SQUIRRELWISDOM_ORIGIN = "https://www.squirrelwisdom.com"

# Scoped key for "caroline-login-v2" (scopes: user:verify, wallet:getBalance)
# -- narrow grant, not the account password. Only used now for the wallet
# status/top-up UI; NOT for reaching Claude. Real value in
# sw_service_keys_local.py (gitignored) -- see sw_api.py's own import comment.
from app.sw_service_keys_local import V2_LOGIN_SERVICE_KEY as SW_SERVICE_KEY

# edition:cut claude-openai answer source (settings, models)
ChatSource = Literal["own-anthropic-oauth", "own-anthropic-key", "none"]

# The Python SDK ships its own bundled claude.exe (a sibling package to the
# Node SDK's own copy) -- same binary family, just resolved via this
# package's own install location instead of a node_modules path.
CLAUDE_EXE = Path(claude_agent_sdk.__path__[0]) / "_bundled" / "claude.exe"


class ResolvedMode:
    __slots__ = ("chat_source", "sw_logged_in")

    def __init__(self, chat_source: ChatSource, sw_logged_in: bool) -> None:
        self.chat_source = chat_source
        self.sw_logged_in = sw_logged_in


# --- settings: a manually-pasted ANTHROPIC_API_KEY, alternative to the
# CLI's own OAuth login -----------------------------------------------------

def _settings_path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "subscription.json"


def _load_settings(workspace_dir: str) -> dict[str, Any]:
    path = _settings_path(workspace_dir)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log_event("engine", "subscription_settings_load_failed", error=str(exc))
        return {}


def get_own_anthropic_api_key(workspace_dir: str) -> str | None:
    key = _load_settings(workspace_dir).get("ownAnthropicApiKey")
    return key.strip() if isinstance(key, str) and key.strip() else None


def _key_mark(key: str) -> str:
    import hashlib

    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def usable_own_anthropic_api_key(workspace_dir: str) -> str | None:
    """The pasted key, unless the provider already rejected it (2026-12-30, live: an invalid key, picked whenever the
    subscription check failed for a moment, was sent again every 90 s all day -- 443 refusals). Saving a key in Settings
    (set_own_anthropic_api_key) lifts the mark."""
    settings = _load_settings(workspace_dir)
    key = get_own_anthropic_api_key(workspace_dir)
    if key and settings.get("ownAnthropicApiKeyRejected") == _key_mark(key):
        return None
    return key


def mark_own_anthropic_api_key_rejected(workspace_dir: str, key: str) -> None:
    """The provider answered authentication_failed to this key: it is not used again until a key is saved anew."""
    settings = _load_settings(workspace_dir)
    if settings.get("ownAnthropicApiKey", "").strip() != key or settings.get("ownAnthropicApiKeyRejected") == _key_mark(key):
        return
    settings["ownAnthropicApiKeyRejected"] = _key_mark(key)
    path = _settings_path(workspace_dir)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    log_event("engine", "own_anthropic_key_rejected_marked")


def set_own_anthropic_api_key(workspace_dir: str, key: str | None) -> None:
    settings = _load_settings(workspace_dir)
    trimmed = key.strip() if key else None
    if trimmed:
        settings["ownAnthropicApiKey"] = trimmed
    else:
        settings.pop("ownAnthropicApiKey", None)
    settings.pop("ownAnthropicApiKeyRejected", None)  # saved on purpose: tried again
    path = _settings_path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


# --- model override: which model a provider uses ----------------------------
# Unset means "automatic" -- the provider's own default, never a name pinned
# here. Claude's choices are the CLI's family aliases (each always resolves to
# that family's current model); OpenAI's come from Codex's own model list.

CLAUDE_MODEL_ALIASES = ("opus", "sonnet", "haiku")
_MODEL_KEYS = {"claude": "claudeModel", "openai": "openaiModel"}


def get_model_override(workspace_dir: str, provider: str) -> str | None:
    value = _load_settings(workspace_dir).get(_MODEL_KEYS[provider])
    return value.strip() if isinstance(value, str) and value.strip() else None


def set_model_override(workspace_dir: str, provider: str, model: str | None) -> None:
    key = _MODEL_KEYS[provider]
    if provider == "claude" and model and model not in CLAUDE_MODEL_ALIASES:
        raise ValueError(f"unknown Claude model: {model}")
    settings = _load_settings(workspace_dir)
    trimmed = model.strip() if model else None
    if trimmed:
        settings[key] = trimmed
    else:
        settings.pop(key, None)
    path = _settings_path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + chr(10), encoding="utf-8")


# edition:end
# --- mode resolve ------------------------------------------------------------

# --- cached account state ----------------------------------------------------
#
# See app/account_state.py's docstring for the incident and the design: the
# Claude login state and the SW balance are computed ONCE (single-flight),
# kept warm in the background, and every reader -- Settings' auth_status/
# mode_get/chat_mode_get/sw_status, and every tab's session start -- just
# reads the cache instead of spawning its own `claude auth status` / making
# its own network call from scratch.

# edition:cut claude auth status
# How old a cached value may be before a reader triggers a background refresh
# (readers still get the old value INSTANTLY -- stale-while-revalidate).
AUTH_STATUS_TTL_S = 120.0
# edition:end
SW_STATUS_TTL_S = 60.0
# How often the background refresher re-checks both, so the cache is warm
# before anyone asks (Settings opening, a tab starting).
ACCOUNT_STATE_REFRESH_INTERVAL_S = 120.0
# edition:cut claude auth status, mode resolve
# `claude auth status` normally answers in ~3 s; anything past this is a
# wedged CLI, not a slow one -- killed (see cli_control._run), and the last
# good value stays in place (see account_state's stale-on-error).
AUTH_STATUS_TIMEOUT_S = 45.0


async def _fetch_claude_auth_status() -> dict[str, Any]:
    from app.cli_control import auth_status as cli_auth_status_raw

    return await cli_auth_status_raw(WORKSPACE_DIR, AUTH_STATUS_TIMEOUT_S)


_claude_auth_status_cache: CachedAsyncValue[dict[str, Any]] = CachedAsyncValue("claude_auth_status", _fetch_claude_auth_status)


async def get_claude_auth_status(*, serve_stale: bool = True) -> dict[str, Any]:
    """The raw `claude auth status` result ({code, stdout, stderr}), from the
    cache. Raises only if there is no value at all AND the very first fetch
    failed."""
    return await _claude_auth_status_cache.get(max_age_s=AUTH_STATUS_TTL_S, serve_stale=serve_stale)


def invalidate_claude_auth_status() -> None:
    """Call right after the user logs in or out of Claude on purpose --
    hard, so nothing shows the old state even for a moment."""
    _claude_auth_status_cache.invalidate(hard=True)


async def _has_own_anthropic_oauth(cwd: str) -> bool:
    """`claude auth status` prints JSON ({loggedIn, email,
    subscriptionType, apiProvider}) -- same shape the frontend already
    parses for the Settings UI. `cwd` is unused now: the login state is
    machine-wide, one cache serves every caller."""
    try:
        r = await get_claude_auth_status()
        if r.get("code") == 0 and json.loads(r.get("stdout") or "{}").get("loggedIn") is True:
            return True
    except Exception as exc:
        log_event("engine", "has_own_anthropic_oauth_failed", error=str(exc))
    # A failed or negative `claude auth status` is not the end of the subscription (2026-12-30, live: four times a day
    # it said "not logged in" while the access token had expired and was about to be refreshed -- 141 sessions went to
    # a bad pasted key instead). The sign-in stored in her Claude home with its refresh token is the subscription: the
    # CLI refreshes the token itself on the next request. A sign-out removes it.
    if _stored_subscription_login(cwd):
        log_event("engine", "own_anthropic_oauth_from_stored_login")
        return True
    return False


def _stored_subscription_login(workspace_dir: str) -> bool:
    from app.claude_home import claude_config_dir

    try:
        stored = json.loads((claude_config_dir(workspace_dir) / ".credentials.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    oauth = stored.get("claudeAiOauth") if isinstance(stored, dict) else None
    return isinstance(oauth, dict) and bool(oauth.get("refreshToken"))


async def chat_mode_eligible(workspace_dir: str, tab_id: str) -> bool:
    """Gates the per-tab "sw" mode (see durability.py's load_chat_mode/
    save_chat_mode): a PAID SquirrelWisdom account -- logged in with a
    positive PIA balance, not just logged in, since the small-model/
    Camerlengo path bills PIA per call and a zero balance means "sw" mode
    would just fail immediately.

    No Claude subscription required (per explicit instruction 2026-10-22:
    SquirrelWisdom is meant to become Caroline's primary and eventually only
    path). The old requirement assumed the small-model path escalates to the
    full SDK mid-turn -- it doesn't: small_model_engine.py's tier ladder ends
    inside the small-model tiers, and an sw-mode tab never even builds an SDK
    session (engine_lifecycle.py's sw-mode branch of _run_loop)."""
    sw = await get_sw_status()
    return sw.logged_in and (sw.balance_pia or 0) > 0


async def resolve_mode(workspace_dir: str, tab_id: str) -> ResolvedMode:
    """own-Anthropic OAuth wins, then a manually-pasted own-Anthropic key,
    else "none". "none" -> the caller (chat_session.py) opens the native
    login window itself before creating query(), since the model can't run
    any tool call at all without a chat source. `tab_id` is unused now
    (kept in the signature so call sites don't churn) -- there's no
    per-tab exhaustion state anymore."""
    sw_logged_in = load_credentials() is not None
    if await _has_own_anthropic_oauth(workspace_dir):
        return ResolvedMode("own-anthropic-oauth", sw_logged_in)
    if usable_own_anthropic_api_key(workspace_dir):
        return ResolvedMode("own-anthropic-key", sw_logged_in)
    return ResolvedMode("none", sw_logged_in)


async def build_options_env(workspace_dir: str, mode: ResolvedMode) -> dict[str, str] | None:
    """Options.env REPLACES the subprocess's environment entirely when
    provided (per the SDK's own contract), it does not merge with the
    process environment automatically -- the branch here that returns a
    value spreads os.environ itself; callers must not do it again on top
    of this. own-anthropic-oauth needs nothing (the CLI's own stored
    login is used) -> returns None."""
    if mode.chat_source == "own-anthropic-key":
        key = usable_own_anthropic_api_key(workspace_dir)
        if not key:
            return None  # race: setting was cleared between resolve_mode() and here
        return {**os.environ, "ANTHROPIC_API_KEY": key}
    return None


# edition:end
# --- SW account status -------------------------------------------------------

class SwStatus:
    __slots__ = ("logged_in", "email", "balance_pia", "balance_error")

    def __init__(self, logged_in: bool, email: str | None, balance_pia: float | None, balance_error: str | None) -> None:
        self.logged_in = logged_in
        self.email = email
        self.balance_pia = balance_pia
        self.balance_error = balance_error


async def _fetch_sw_status() -> SwStatus:
    """The real work (a session mint plus a v2 wallet:getBalance call --
    measured >= 9 s), uncached; see get_sw_status for the cached entry
    point everything else uses. A failure RAISES here (rather than being
    packaged as a SwStatus with balance_error) so the cache keeps the last
    GOOD balance instead of replacing it with an error for a whole TTL."""
    creds = load_credentials()
    if not creds:
        return SwStatus(False, None, None, None)
    email = creds["email"]
    session = await mint_v2_session(creds["email"], creds["password"])
    async with httpx.AsyncClient(verify=ssl_context(), timeout=30.0) as client:
        try:
            res = await client.post(API_URL, json={"command": "wallet:getBalance", "key": SW_SERVICE_KEY, "session": session})
        except httpx.TransportError as exc:
            sw_reach.failed(f"{type(exc).__name__}: {exc}")
            raise
        sw_reach.status(res.status_code)
        data = res.json()
    if data.get(".status") != "ok":
        raise RuntimeError(str(data.get(".reason") or "Balance check failed"))
    balance_pia = float((data.get("balances") or {}).get("PIA") or 0)
    return SwStatus(True, email, balance_pia, None)


_sw_status_cache: CachedAsyncValue[SwStatus] = CachedAsyncValue("sw_status", _fetch_sw_status)


def invalidate_sw_status() -> None:
    """Call when the balance is about to change on purpose (a top-up) --
    hard, so the next read waits for the real new number."""
    _sw_status_cache.invalidate(hard=True)


async def get_sw_status(*, serve_stale: bool = True) -> SwStatus:
    """Backs the Settings "Account & Billing" section -- needs the actual
    PIA balance (a real v2 wallet:getBalance call), not just "is SW login
    configured at all". Served from the cache (see account_state.py) --
    only the "is anyone logged in / as whom" part is read fresh, from the
    local credentials file, every call, so a logout (or a login as a
    different account) shows up instantly without any invalidation."""
    creds = load_credentials()
    if not creds:
        return SwStatus(False, None, None, None)
    email = creds["email"]
    try:
        cached = await _sw_status_cache.get(max_age_s=SW_STATUS_TTL_S, serve_stale=serve_stale)
        if cached.email != email:
            # A different account than the one the cached balance belongs to.
            _sw_status_cache.invalidate(hard=True)
            cached = await _sw_status_cache.get(max_age_s=SW_STATUS_TTL_S, serve_stale=False)
        return cached
    except Exception as exc:
        return SwStatus(True, email, None, str(exc))


async def run_account_state_refresher() -> None:
    """Started once at backend startup (main.py): computes both cached values
    immediately -- so by the time anyone opens Settings or a tab starts, the
    answer is already there -- and re-checks every
    ACCOUNT_STATE_REFRESH_INTERVAL_S so it stays warm. A failure of either
    is logged by the cache itself and simply retried next round."""
    while True:
        # edition:cut claude auth status
        try:
            await _claude_auth_status_cache.refresh()
        except Exception:
            pass
        # edition:end
        if load_credentials():
            try:
                await _sw_status_cache.refresh()
            except Exception:
                pass
        await asyncio.sleep(ACCOUNT_STATE_REFRESH_INTERVAL_S)


# --- top-up / pay ------------------------------------------------------------

DEFAULT_TOPUP_AMOUNT_MINOR = 1000  # $10.00
DEFAULT_TOPUP_CURRENCY = "USD"
# the buyer's choice of where to pay -> Camerlengo's route that makes the order; both credit the same PIA wallet
TOPUP_PROVIDERS = {"revolut": "/revolut/topups", "paypal": "/paypal/orders"}


async def create_topup_checkout_url(provider: str = "revolut", amount_minor: int = DEFAULT_TOPUP_AMOUNT_MINOR) -> str:
    """Creates a top-up order with the chosen provider and returns its
    checkout_url. verify_password mints a V2 session (user:verify ->
    Api2Auth.make_session); the routes are legacy-style REST endpoints whose
    ?session= Camerlengo resolves against both session stores."""
    if provider not in TOPUP_PROVIDERS:
        raise ValueError(f"Unknown payment provider: {provider}")
    if not isinstance(amount_minor, int) or not 100 <= amount_minor <= 100_000:
        raise ValueError("The amount must be from 1 to 1000 US dollars.")
    creds = load_credentials()
    if not creds:
        raise RuntimeError("Not logged in to SquirrelWisdom.")
    session = await verify_password(creds["email"], creds["password"])
    url = f"{SQUIRRELWISDOM_ORIGIN}{TOPUP_PROVIDERS[provider]}?session={urllib.parse.quote(session)}"
    async with httpx.AsyncClient(verify=ssl_context(), timeout=30.0) as client:
        res = await client.post(url, json={"currency": DEFAULT_TOPUP_CURRENCY, "amount_minor": amount_minor, "purpose": "wallet_topup"})
        data = res.json()
    checkout_url = data.get("checkout_url")
    if not checkout_url:
        raise RuntimeError(f"Could not start a top-up: {data}")
    return checkout_url
