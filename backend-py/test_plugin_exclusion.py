"""CAROLINE_EXCLUDED_PLUGINS leaves named plugins out of discover_plugins(); unset leaves everything in."""
from app.plugins import loader


def test_excluded_plugins_are_left_out(monkeypatch):
    monkeypatch.delenv("CAROLINE_EXCLUDED_PLUGINS", raising=False)
    everything = {p.name for p in loader.discover_plugins()}
    assert "wikipedia" in everything

    monkeypatch.setenv("CAROLINE_EXCLUDED_PLUGINS", " wikipedia , image-gen ,")
    kept = {p.name for p in loader.discover_plugins()}
    assert "wikipedia" not in kept and "image-gen" not in kept
    assert kept == everything - {"wikipedia", "image-gen"}


def test_unset_excludes_nothing(monkeypatch):
    monkeypatch.delenv("CAROLINE_EXCLUDED_PLUGINS", raising=False)
    assert loader.excluded_plugin_names() == set()
