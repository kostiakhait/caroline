"""The end of an AI limit is one pause for everybody who works on it (the owner, 2027-01-01: «контроль над исполнителями не
терялся, в т.ч. при окончании токенов и смене подписки»).

A pause belongs to a mode (claude, openai, sw) and the account it ran on. While it holds, every task, agent and dialogue of
that mode waits; one of them at a time asks whether the limit is back (every PROBE_EVERY_S, the interval every retry here
always had), the others do not. The owner sees it on the status bar, never in the chat. When an answer comes, or the account is another one, the
work goes on by itself: the dialogues first, then the tasks by importance, one per tick, so they do not all start at once.

Money of the SquirrelWisdom wallet is not a pause of this kind: app/plugins/sw_api.py and app/sw_reach.py watch it and hold
every mode; held() only says so to those who ask before they start something.

State: <workspace>/limit-pauses.json. Accounts are kept as fingerprints, never as names or keys."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable

from app import file_mirror
from app import workspace_dir as _ws
from app.logging_setup import log_event

MODES = ("claude", "openai", "sw")
PROBE_EVERY_S = 90.0        # API_RETRY_INTERVAL_MS, the retry of every session until now
LIMIT_REASONS = ("cc_cli_limit_message", "rate_limit_rejected", "api_retry:rate_limit", "billing_error", "engine_error:rate_limit",
                 "engine_error:billing_error")

_waits: list["LimitWait"] = []
_next_probe: dict[str, float] = {}      # mode -> monotonic time of the next question whether the limit is back
_active = False                         # the loop that moves the waits on runs in this process (app/akinakes_agents.py)
_cache: tuple[str, dict[str, Any]] | None = None


def activate(on: bool = True) -> None:
    global _active
    _active = on


def active() -> bool:
    return _active


def mode_of(session: Any) -> str:
    """The mode a session runs in: claude, openai or sw (Codex on SquirrelWisdom's models)."""
    if getattr(session, "engine_kind", "claude") != "openai":
        return "claude"
    return "sw" if getattr(session, "engine_sw", False) else "openai"


def is_limit(reason: str) -> bool:
    return reason.startswith(LIMIT_REASONS)


# ---------------------------------------------------------------- state

def _path() -> Path:
    return Path(_ws.WORKSPACE_DIR) / "limit-pauses.json"


def _load() -> dict[str, Any]:
    global _cache
    key = str(_path())
    if _cache is not None and _cache[0] == key:
        return _cache[1]
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("pauses", {})
    data.setdefault("accounts", {})
    _cache = (key, data)
    return data


def _save() -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(_load(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def reset_for_tests() -> None:
    global _cache
    _cache = None
    _waits.clear()
    _next_probe.clear()
    activate(False)


# ---------------------------------------------------------------- the accounts

def _mark(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(file_mirror.read_text(path) or "")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def account_of(mode: str) -> str | None:
    """A fingerprint of the account this mode runs on now; None when it cannot be read, which never counts as a change."""
    ws = str(_ws.WORKSPACE_DIR)
    try:
        if mode == "claude":
            from app.claude_home import claude_config_dir
            from app.subscription_mode import usable_own_anthropic_api_key

            oauth = _json(claude_config_dir(ws) / ".claude.json").get("oauthAccount") or {}
            if oauth.get("accountUuid"):
                return _mark(f"claude:{oauth['accountUuid']}:{oauth.get('organizationUuid') or ''}")
            key = usable_own_anthropic_api_key(ws)
            return _mark(f"claude-key:{key}") if key else None
        if mode == "openai":
            from app.openai_mode import codex_home_dir

            auth = _json(Path(codex_home_dir(ws)) / "auth.json")
            account = (auth.get("tokens") or {}).get("account_id")
            if account:
                return _mark(f"openai:{account}")
            return _mark(f"openai-key:{auth['OPENAI_API_KEY']}") if auth.get("OPENAI_API_KEY") else None
        from app.login_api import logged_in_email

        email = logged_in_email()
        return _mark(f"sw:{email}") if email else None
    except Exception as exc:  # noqa: BLE001 -- not read: no change is claimed
        log_event("engine", "limit_account_unreadable", mode=mode, error=type(exc).__name__)
        return None


def changed_accounts() -> list[str]:
    """The modes whose account is another one than when last looked at. Each change is reported once; its pause is over."""
    data, out, dirty = _load(), [], False
    for mode in MODES:
        now = account_of(mode)
        if not now or data["accounts"].get(mode) == now:
            continue
        before, data["accounts"][mode], dirty = data["accounts"].get(mode), now, True
        if before:
            out.append(mode)
            data["pauses"].pop(mode, None)
            _next_probe.pop(mode, None)
            log_event("engine", "ai_account_changed", mode=mode)
    if dirty:
        _save()
    return out


# ---------------------------------------------------------------- the pause

def paused(mode: str) -> dict[str, Any] | None:
    return _load()["pauses"].get(mode)


def held(mode: str) -> str:
    """Why nothing of this mode may start now: its limit, the wallet, the server out of reach; "" when it may."""
    pause = paused(mode)
    if pause:
        return "the AI limit is used up"
    from app import sw_reach
    from app.plugins.sw_api import get_funds_exhausted_reason

    if get_funds_exhausted_reason():
        return "the piastre balance is used up"
    return "squirrelwisdom.com is out of reach" if sw_reach.unreachable_reason() else ""


def still_rejected(info: dict[str, Any] | None) -> bool:
    """Whether what the engine last said of its limit still holds: a refusal whose reset time has passed says nothing of now."""
    if not info or info.get("status") != "rejected":
        return False
    return not info.get("resets_at") or float(info["resets_at"]) > time.time()


def hit(mode: str, tab_id: str, reason: str, text: str = "") -> bool:
    """The limit of this mode was met. text: the engine's own words of it, for the status bar. True: this begins the pause."""
    data = _load()
    _next_probe[mode] = time.monotonic() + PROBE_EVERY_S
    if mode in data["pauses"]:
        return False
    data["pauses"][mode] = {"at": time.time(), "account": account_of(mode), "tab": tab_id, "reason": reason[:200], "text": text}
    _save()
    log_event("engine", "ai_limit_pause_began", mode=mode, tab_id=tab_id, reason=reason[:200], waiting=len(_waits))
    return True


def answered(mode: str) -> None:
    """A real answer of the model came on this mode: its limit is back."""
    data = _load()
    if data["pauses"].pop(mode, None) is None:
        return
    _next_probe.pop(mode, None)
    _save()
    log_event("engine", "ai_limit_pause_over", mode=mode, waiting=len(_waits))


def probe_due(mode: str) -> bool:
    return mode in _load()["pauses"] and time.monotonic() >= _next_probe.get(mode, 0.0)


def probe_started(mode: str) -> None:
    """Somebody is asking now; should its answer never come, the next one asks after the same interval."""
    _next_probe[mode] = time.monotonic() + PROBE_EVERY_S


# ---------------------------------------------------------------- those who wait

class LimitWait:
    """Stands where a session keeps its retry timer: pending while it waits, and cancelled the same way."""

    def __init__(self, mode: str, tab_id: str, fire: Callable[[], None], dialogue: bool) -> None:
        self.mode, self.tab_id, self._fire, self.dialogue = mode, tab_id, fire, dialogue
        _waits.append(self)

    def cancel(self) -> None:
        if self in _waits:
            _waits.remove(self)

    def go(self) -> None:
        self.cancel()
        self._fire()


def waits(mode: str | None = None) -> list[LimitWait]:
    return sorted((w for w in _waits if mode is None or w.mode == mode), key=lambda w: not w.dialogue)


def move_waits() -> bool:
    """One step of the loop: lets one waiting session go on where nothing is paused, and has one ask where the time to ask
    has come. True when a session went on or asks: the tasks take their turn at the next step."""
    for wait in waits():
        if paused(wait.mode) and not probe_due(wait.mode):
            continue
        asks = bool(paused(wait.mode))
        if asks:
            probe_started(wait.mode)
        log_event("engine", "ai_limit_wait_goes_on", mode=wait.mode, tab_id=wait.tab_id, asks=asks)
        try:
            wait.go()
        except Exception as exc:  # noqa: BLE001 -- the next one goes at the next step
            log_event("engine", "ai_limit_wait_failed", tab_id=wait.tab_id, error=str(exc)[:200])
        return True
    return False
