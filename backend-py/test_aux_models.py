"""The models of Caroline's auxiliary work (2026-12-29): microagents of class nano on DeepSeek V4.1 Flash 1214, the narrator
on GLM 5.3 Flash, mini and the verifiers on 1017. Run: python -m pytest test_aux_models.py -q"""

from app import aux_models


def test_microagents_and_narrator_have_their_own_models():
    assert aux_models.for_class("nano") == "deepseek/deepseek-v4.1-flash-1214"
    assert aux_models.for_class("mini") == aux_models.verifier() == "deepseek/deepseek-v4.1-flash-1017"
    assert aux_models.narrator() == "z-ai/glm-5.3-flash"
    assert aux_models.for_class("large") is None


def test_off_gives_every_call_back_to_the_server(monkeypatch):
    monkeypatch.setattr(aux_models, "ON", False)
    assert aux_models.for_class("nano") is None and aux_models.narrator() is None and aux_models.verifier() is None
