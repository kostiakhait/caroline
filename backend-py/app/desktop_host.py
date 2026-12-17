"""Is this a desktop Caroline -- one that may put programs and engine skills on the computer it runs on? A hosted
deployment (the Ferret browser editor, a container) is told apart by having no shell of its own."""

from __future__ import annotations


def is_desktop() -> bool:
    from app.plugins.loader import excluded_plugin_names, only_plugin_names

    only = only_plugin_names()
    return "shell" not in excluded_plugin_names() and (only is None or "shell" in only)
