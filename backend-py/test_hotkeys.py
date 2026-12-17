"""Her global hotkeys as workspace settings (read by the RoCat host from GET /api/settings/hotkeys).
Run: python -m pytest test_hotkeys.py -q"""
from pathlib import Path

import pytest

from app import owner_settings

WS_KEYS = ("hotkeys.modifiers", "hotkeys.virtual_key", "hotkeys.voice_modifiers", "hotkeys.voice_virtual_key")


def test_defaults_are_ctrl_alt_c_and_ctrl_shift_c(tmp_path):
    got = [owner_settings.get(str(tmp_path), k) for k in WS_KEYS]
    assert got == [2 | 1, 0x43, 2 | 4, 0x43]


def test_values_are_stored_in_the_workspace_and_checked(tmp_path):
    ws = str(tmp_path)
    assert owner_settings.set_value(ws, "hotkeys.modifiers", 2 | 4) == 6
    assert owner_settings.set_value(ws, "hotkeys.virtual_key", 0x70) == 0x70
    assert owner_settings.get(ws, "hotkeys.virtual_key") == 0x70 and (tmp_path / "owner_settings.json").is_file()
    for key, bad in (("hotkeys.modifiers", 0), ("hotkeys.modifiers", 16), ("hotkeys.virtual_key", 0), ("hotkeys.virtual_key", 300),
                     ("hotkeys.virtual_key", 67.5), ("hotkeys.voice_modifiers", True)):
        with pytest.raises((ValueError, TypeError)):
            owner_settings.set_value(ws, key, bad)
    assert owner_settings.get(ws, "hotkeys.modifiers") == 6


def test_routes_and_page_are_wired():
    here = Path(__file__).parent
    main = (here / "app" / "main.py").read_text(encoding="utf-8")      # main.py needs fastapi: read as text
    assert '@app.get("/api/settings/hotkeys")' in main and '@app.post("/api/settings/hotkeys")' in main
    assert '"/api/settings/hotkeys")' in main and "hosted()" in main
    js = (here.parent / "Windows" / "Caroline" / "wwwroot" / "chat.js").read_bytes().decode("latin-1")
    html = (here.parent / "Windows" / "Caroline" / "wwwroot" / "chat.html").read_text(encoding="utf-8")
    assert 'type: "hotkeys_changed"' in js and "/api/settings/hotkeys" in js and 'id="hotkeysSection"' in html
