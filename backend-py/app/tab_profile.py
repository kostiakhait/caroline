"""The profile of a TAB (chat session): one backend process, several kinds of tab (RoCat decision 15, 2026-12-12).

Until now the "Ferret constructor" mode was switched on for the whole process by environment variables
(CAROLINE_FERRET_EDITOR, CAROLINE_PRODUCT_ROLE_FILE, CAROLINE_ONLY_PLUGINS, CAROLINE_EXCLUDED_PLUGINS, CAROLINE_EXCLUDED_TOOLS,
CAROLINE_NO_NATIVE_TOOLS, CAROLINE_SKILL_DIRS). Those variables keep working exactly as before (the server deployment, the akinakes
containers): they describe the process profile, which every tab without a profile of its own has. A tab may carry its own profile
(register_tab_profile); then that tab, and only that tab, gets the constructor's role, plugins, policies and advisor, while the other
tabs of the same process stay what the process is (the secretary).

Which tab is "current" is the tab of the turn that is running: session_context.get_tab_id() (a contextvar every session loop and every
tool executor thread sets), or a tab id a caller hands in.

Nothing here is read at import time, so a test (or a host) can change the environment and the registry at any moment."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from app import session_context

# A profile field set to None means "as the process has it" (the environment variable); a set field replaces / adds to it as documented.
@dataclass(frozen=True)
class TabProfile:
    name: str
    constructor: bool = False                          # the Ferret game constructor: its role, policies, advisor and the Ferret tool plugin
    role_file: str | None = None                       # the text of her role (like CAROLINE_PRODUCT_ROLE_FILE); None = the process's
    only_plugins: frozenset[str] | None = None         # exactly these plugins (like CAROLINE_ONLY_PLUGINS); None = the process's
    excluded_plugins: frozenset[str] = frozenset()     # left out in addition to the process's CAROLINE_EXCLUDED_PLUGINS
    excluded_tools: frozenset[str] = frozenset()       # tools taken out in addition to the process's CAROLINE_EXCLUDED_TOOLS
    no_native_tools: bool = False                      # like CAROLINE_NO_NATIVE_TOOLS=1 for this tab
    skill_dirs: tuple[str, ...] = ()                   # skill folders in addition to the process's CAROLINE_SKILL_DIRS

    def key(self) -> str:
        return self.name


# What the owner named for the constructor (2026-12-14: an isolated entity with no tools for mail, calendar, documents or messengers and no
# secretary instructions; only the accounts are shared. That includes the account's cloud memory, the Notes, the reminders, the phone and
# the owner's profile, all of which are the secretary's; 2026-11-27..12-03: its turn is
# not cut, it never resumes by itself, its requests all go through the cascade, the skills are read with use_skill/read_skill_file).
# The server deployment also leaves out the shell, the files, the viewer and the desktop plugins because they would act on the SERVER;
# a tab on the person's own computer does not (RoCat plan 4.3.4), so those are not in this profile.
CONSTRUCTOR_EXCLUDED_PLUGINS = frozenset({
    "email", "email-batch", "anvar",                                                                      # mail
    "messenger", "telegram", "whatsapp", "signal", "slack", "discord", "facebook", "linkedin",            # messengers
    "messengers_search", "ratatosk", "message_reports", "send_permissions", "contacts", "companion",
    "calendar", "owner_calendar", "scheduler",                                                            # calendar and reminders
    "notes", "document_service", "document_write",                                                        # documents
    "memory", "memory-search", "event_memory", "topics", "owner_profile",                                 # the secretary's memory
})
CONSTRUCTOR_EXCLUDED_TOOLS = frozenset({"import_skill", "list_skills"})


def constructor_profile(**changes) -> TabProfile:
    base = TabProfile(name="constructor", constructor=True, excluded_plugins=CONSTRUCTOR_EXCLUDED_PLUGINS,
                      excluded_tools=CONSTRUCTOR_EXCLUDED_TOOLS, no_native_tools=True)
    return replace(base, **changes) if changes else base


_by_tab: dict[str, TabProfile] = {}


def register_tab_profile(tab_id: str, profile: TabProfile | None) -> None:
    """Gives a tab its profile (None takes it away). Must happen before the tab's ChatSession starts, so that what the session does at
    its start (dropping unfinished work, the first prompt) already knows what the tab is."""
    if profile is None:
        _by_tab.pop(tab_id, None)
    else:
        _by_tab[tab_id] = profile


def for_tab(tab_id: str | None = None) -> TabProfile | None:
    """The profile of this tab (or of the tab of the running turn); None when the tab has none of its own."""
    tab = tab_id if tab_id is not None else session_context.get_tab_id()
    return _by_tab.get(tab) if tab else None


def process_is_constructor() -> bool:
    return os.environ.get("CAROLINE_FERRET_EDITOR") == "1"


def is_constructor(tab_id: str | None = None) -> bool:
    """The Ferret constructor for this tab: the whole process is one (the server deployment), or this tab's own profile says so."""
    if process_is_constructor():
        return True
    profile = for_tab(tab_id)
    return bool(profile and profile.constructor)


def kind_key(tab_id: str | None = None) -> str:
    """A short name of what this tab is, for caches that must not be shared between kinds of tab ("" = the process's own)."""
    profile = for_tab(tab_id)
    return profile.key() if profile else ""


def _env_set(var: str) -> set[str]:
    return {n.strip() for n in os.environ.get(var, "").split(",") if n.strip()}


def excluded_plugins(tab_id: str | None = None) -> set[str]:
    profile = for_tab(tab_id)
    own = set(profile.excluded_plugins) if profile else set()
    if process_is_constructor():    # a host that only sets CAROLINE_FERRET_EDITOR (RoCat) gets the same limits as a constructor tab
        own |= CONSTRUCTOR_EXCLUDED_PLUGINS
    return _env_set("CAROLINE_EXCLUDED_PLUGINS") | own


def only_plugins(tab_id: str | None = None) -> set[str] | None:
    profile = for_tab(tab_id)
    if profile and profile.only_plugins is not None:
        return set(profile.only_plugins)
    raw = os.environ.get("CAROLINE_ONLY_PLUGINS")
    if raw is None or not raw.strip():
        return None
    return {n.strip() for n in raw.split(",") if n.strip()}


def excluded_tools(tab_id: str | None = None) -> set[str]:
    profile = for_tab(tab_id)
    own = set(profile.excluded_tools) if profile else set()
    if process_is_constructor():
        own |= CONSTRUCTOR_EXCLUDED_TOOLS
    return _env_set("CAROLINE_EXCLUDED_TOOLS") | own


def no_native_tools(tab_id: str | None = None) -> bool:
    profile = for_tab(tab_id)
    return os.environ.get("CAROLINE_NO_NATIVE_TOOLS") == "1" or bool(profile and profile.no_native_tools)


def skill_dirs(tab_id: str | None = None) -> list[str]:
    profile = for_tab(tab_id)
    return [e.strip() for e in (os.environ.get("CAROLINE_SKILL_DIRS") or "").split(os.pathsep) if e.strip()] + list(profile.skill_dirs if profile else ())


def role_file(tab_id: str | None = None) -> str | None:
    profile = for_tab(tab_id)
    if profile and profile.role_file:
        return profile.role_file
    return os.environ.get("CAROLINE_PRODUCT_ROLE_FILE") or None


# Local stores of a tab's own kind. The working memory, the action ledger and the topic list live in the workspace folder and are read
# into the prompt of every tab; a tab with a profile of its own keeps its own copies in a folder of its own, so nothing a builder tab
# remembers or does shows in a secretary tab and the other way round. A tab without a profile (and the whole server deployment, where
# the process is the constructor) uses the workspace folder itself, exactly where its data has always been.
PROFILES_DIR = "tab-profiles"


def state_dir(workspace_dir: str, tab_id: str | None = None) -> str:
    profile = for_tab(tab_id)
    if profile is None:
        return workspace_dir
    path = Path(workspace_dir)
    if path.parent.name == PROFILES_DIR:                # already a profile's folder
        return workspace_dir
    folder = path / PROFILES_DIR / profile.key()
    folder.mkdir(parents=True, exist_ok=True)
    return str(folder)


# How a tab declares its profile: the connection parameter of its chat WebSocket, /?tab=<id>&profile=<name>. It is read before the tab's
# ChatSession exists, and the page repeats it on every reconnect, so the profile is always known to what the session does at its start.
PROFILE_PARAM = "profile"
CONSTRUCTOR_ROLE_FILE_ENV = "CAROLINE_CONSTRUCTOR_ROLE_FILE"      # set by the RoCat host; falls back to CAROLINE_PRODUCT_ROLE_FILE
CONSTRUCTOR_SKILL_DIRS_ENV = "CAROLINE_CONSTRUCTOR_SKILL_DIRS"    # os.pathsep-separated, set by the RoCat host; added to CAROLINE_SKILL_DIRS


def profile_by_name(name: str | None) -> TabProfile | None:
    if (name or "").strip().lower() == "constructor":
        dirs = tuple(e.strip() for e in (os.environ.get(CONSTRUCTOR_SKILL_DIRS_ENV) or "").split(os.pathsep) if e.strip())
        return constructor_profile(role_file=os.environ.get(CONSTRUCTOR_ROLE_FILE_ENV) or None, skill_dirs=dirs)
    return None


def declare_from_connection(tab_id: str, query_params) -> TabProfile | None:
    """Registers (or, when the parameter is absent or unknown, removes) the profile of the tab that connects. Returns it."""
    profile = profile_by_name(query_params.get(PROFILE_PARAM))
    register_tab_profile(tab_id, profile)
    return profile
