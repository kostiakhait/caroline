"""Applies the organization's settings to this agent's Caroline before it works.

The organization owns these, set at registration and changed in akinakes' settings (auth_svc): its SquirrelWisdom
account (email + password), an optional Anthropic API key, its name, the engine its agents run on and its Claude
subscription sign-in (a `claude setup-token` token, put into CLAUDE_CODE_OAUTH_TOKEN). The agent reads them from auth_svc's internal
endpoint (the per-org Docker network is the boundary, no port is published) and writes them where desktop Caroline keeps
the same things: credentials.json (sw_api.save_credentials), subscription.json (subscription_mode), owner_profile.json.
Run at startup and before every task, so a changed key needs no restart.

Role identity comes from env, not from the organization: AGENT_PERSONA_NAME / AGENT_PERSONA_BIO fill persona.json's
"custom" profile. The owner is the organization (its name from auth_svc) unless AKINAKES_OWNER_NAME is set, which is
the person who added the agent.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx

from app.logging_setup import log_event

ENDPOINT = "/api/internal/agent-settings"

# The engine every agent of the organization runs on, from its settings (owner, 2026-12-03: one engine per organization,
# Claude in use, SW not used). "" until auth_svc says; then akinakes_channel.chat_mode() falls back to the env.
ENGINES = ("claude", "openai")
_org_engine = ""

# The organization's Claude subscription sign-in (`claude setup-token`, done in akinakes' settings): the CLI reads it from
# the environment, so it is put there for every Claude process this agent starts from now on.
CLAUDE_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"


def org_engine() -> str:
    return _org_engine


def _apply_engine(engine: str) -> None:
    global _org_engine
    engine = engine if engine in ENGINES else ""
    if engine != _org_engine:
        _org_engine = engine
        log_event("plugin:akinakes-org", "engine_applied", engine=engine or "(not set)")


def _apply_claude_token(token: str) -> None:
    if token == os.environ.get(CLAUDE_TOKEN_ENV, ""):
        return
    if token:
        os.environ[CLAUDE_TOKEN_ENV] = token
    else:
        os.environ.pop(CLAUDE_TOKEN_ENV, None)
    from app.subscription_mode import invalidate_claude_auth_status
    invalidate_claude_auth_status()
    log_event("plugin:akinakes-org", "claude_sign_in_applied", is_set=bool(token))


def engine_unready_reason(workspace_dir: str, mode: str) -> str | None:
    """Why the organization's agents cannot work on this engine, in words for the person who asked; None when they can.
    Checked before a task is taken, so a missing sign-in is answered at once instead of a turn that cannot start."""
    if mode == "claude":
        from app.subscription_mode import get_own_anthropic_api_key
        if os.environ.get(CLAUDE_TOKEN_ENV) or get_own_anthropic_api_key(workspace_dir):
            return None
        return ("This organization's agents are not signed in to Claude, so they cannot do this. An administrator signs "
                "in under Settings, Organization agents, Claude subscription.")
    if mode == "openai":
        from app.openai_mode import openai_unavailable_reason
        reason = openai_unavailable_reason(workspace_dir)
        return f"This organization's agents cannot use Codex: {reason}" if reason else None
    return None


def apply_persona_from_env(workspace_dir: str) -> bool:
    name = (os.environ.get("AGENT_PERSONA_NAME") or "").strip()
    if not name:
        return False
    from app.persona import _persona_path  # noqa: PLC2701 -- the file this env is the source of
    custom = {"name": name, "gender": os.environ.get("AGENT_PERSONA_GENDER", "").strip(), "age": os.environ.get("AGENT_PERSONA_AGE", "").strip(), "bio": os.environ.get("AGENT_PERSONA_BIO", "").strip()}
    wanted = {"profileKey": "custom", "custom": custom}
    path: Path = _persona_path(workspace_dir)
    try:
        if json.loads(path.read_text(encoding="utf-8")) == wanted:
            return False
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(wanted, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log_event("plugin:akinakes-org", "persona_written", name=name)
    return True


async def fetch_org_settings() -> dict[str, Any] | None:
    base = (os.environ.get("AUTH_SVC_URL") or "").strip().rstrip("/")
    if not base:
        return None
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{base}{ENDPOINT}", headers={"X-Internal-Token": os.environ.get("INTERNAL_API_TOKEN", "")})
        resp.raise_for_status()
        return resp.json()


async def apply_org_settings(workspace_dir: str) -> None:
    settings = await fetch_org_settings()
    if settings is None:
        return
    from app.plugins.sw_api import load_credentials
    from app.login_api import verify_and_save_login

    email = (settings.get("sw_email") or "").strip().lower()
    password = settings.get("sw_password") or ""
    current = load_credentials()
    if email and password and (current is None or current.get("email") != email or (current.get("password") and current.get("password") != password)):
        result = await verify_and_save_login(email, password)
        log_event("plugin:akinakes-org", "sw_login_applied", ok=result.ok, error=result.error)

    from app.subscription_mode import get_own_anthropic_api_key, invalidate_claude_auth_status, set_own_anthropic_api_key
    key = (settings.get("anthropic_api_key") or "").strip() or None
    if key != get_own_anthropic_api_key(workspace_dir):
        set_own_anthropic_api_key(workspace_dir, key)
        invalidate_claude_auth_status()
        log_event("plugin:akinakes-org", "anthropic_key_applied", is_set=bool(key))

    _apply_engine((settings.get("agent_engine") or "").strip().lower())
    _apply_claude_token((settings.get("claude_oauth_token") or "").strip())

    from app.owner_profile import get_owner_profile, save_owner_profile
    owner = (os.environ.get("AKINAKES_OWNER_NAME") or settings.get("org_name") or "").strip()
    if owner and get_owner_profile(workspace_dir).name != owner:
        save_owner_profile(workspace_dir, name=owner)
        log_event("plugin:akinakes-org", "owner_applied", owner=owner)
