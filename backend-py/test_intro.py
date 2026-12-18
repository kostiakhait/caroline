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
