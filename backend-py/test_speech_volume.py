"""app/speech_volume.py. Run: python -m pytest test_speech_volume.py -q"""
import asyncio

from app import speech_volume as sv


def test_the_rule():
    assert sv.plan(0.3, False) == {"set_muted": False, "set_volume": True}
    assert sv.plan(0.5, False) == {"set_muted": False, "set_volume": False}
    assert sv.plan(0.8, False) == {"set_muted": False, "set_volume": False}      # above 50%: left as it is
    assert sv.plan(0.8, True) == {"set_muted": True, "set_volume": False}        # muted: sound on, volume kept
    assert sv.plan(0.1, True) == {"set_muted": True, "set_volume": True}


def test_raised_while_speaking_and_put_back(monkeypatch):
    state = {"v": 0.2, "m": True}
    monkeypatch.setattr(sv, "_get", lambda: (state["v"], state["m"]))
    monkeypatch.setattr(sv, "_set", lambda volume=None, muted=None: (state.update(v=volume) if volume is not None else None, state.update(m=muted) if muted is not None else None))
    sv._speaking.clear(); sv._saved = None

    async def go():
        await sv.speech_state("1", True)
        assert state == {"v": 0.5, "m": False}
        await sv.speech_state("2", True)          # a second tab: nothing more to do
        await sv.speech_state("1", False)
        assert state == {"v": 0.5, "m": False}    # the other tab still speaks
        await sv.speech_state("2", False)
        assert state == {"v": 0.2, "m": True}
    asyncio.run(go())


def test_a_change_by_the_person_is_not_overwritten(monkeypatch):
    state = {"v": 0.2, "m": False}
    monkeypatch.setattr(sv, "_get", lambda: (state["v"], state["m"]))
    monkeypatch.setattr(sv, "_set", lambda volume=None, muted=None: state.update(v=volume if volume is not None else state["v"], m=muted if muted is not None else state["m"]))
    sv._speaking.clear(); sv._saved = None

    async def go():
        await sv.speech_state("1", True)
        state["v"] = 0.9                          # the person turned it up
        await sv.speech_state("1", False)
        assert state["v"] == 0.9
    asyncio.run(go())


def test_sound_signal_sends_the_clip_through_the_speech_queue(monkeypatch):
    from app.plugins import voice_playback_plugin as pl

    sent = []

    async def send(evt):
        sent.append(evt)
    monkeypatch.setattr(pl, "get_send", lambda: send)
    out = asyncio.run(pl.sound_signal({"kind": "chime", "count": 2}, None))
    assert len(sent) == 2 and sent[0]["type"] == "play_speech" and sent[0]["animated"] is False and sent[0]["audioBase64"]
    assert "chime" in out["text"]
    import pytest
    with pytest.raises(ValueError):
        asyncio.run(pl.sound_signal({"kind": "siren"}, None))
