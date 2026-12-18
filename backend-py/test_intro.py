"""app/intro.py. Run: python -m pytest test_intro.py -q"""
from app import intro


def test_every_interface_language_has_a_recording():
    from app.intro_texts import TEXTS

    for code in TEXTS:
        assert (intro.AUDIO_DIR / f"{code}.mp3").stat().st_size > 100_000, code


def test_played_once_in_the_interface_language(tmp_path):
    first = intro.message(str(tmp_path), "ru")
    assert first and first["animated"] and first["type"] == "play_speech" and first["audioBase64"]
    assert (tmp_path / intro.FLAG).read_text(encoding="utf-8").count("ru") == 1
    assert intro.message(str(tmp_path), "ru") is None


def test_unknown_language_falls_back_to_english(tmp_path):
    assert intro.audio_for("xx").name == "en.mp3"
    assert intro.audio_for("no").name == "nb.mp3"


def test_ferret_comes_the_day_after_the_models(tmp_path, monkeypatch):
    ws = str(tmp_path)
    monkeypatch.setattr(intro, "_today", lambda: "2026-12-18")
    assert intro.ferret_message(ws, "ru") is None            # the models have not arrived
    intro.note_models_arrived(ws)
    assert intro.ferret_message(ws, "ru") is None            # the same day
    monkeypatch.setattr(intro, "_today", lambda: "2026-12-19")
    event = intro.ferret_message(ws, "ru")
    assert event and event["animated"] and (tmp_path / intro.FERRET_FLAG).exists()
    assert intro.ferret_message(ws, "ru") is None            # once


def test_ferret_waits_for_the_first_start_after_the_day(tmp_path, monkeypatch):
    ws = str(tmp_path)
    monkeypatch.setattr(intro, "_today", lambda: "2026-12-18")
    intro.note_models_arrived(ws)
    monkeypatch.setattr(intro, "_today", lambda: "2026-12-25")   # RoCat was not opened for a week
    assert intro.ferret_message(ws, "xx") is not None            # English recording


def test_every_language_has_the_ferret_recording():
    from app.intro_ferret_texts import FERRET

    for code in FERRET:
        assert (intro.AUDIO_DIR / f"ferret-{code}.mp3").stat().st_size > 100_000, code
