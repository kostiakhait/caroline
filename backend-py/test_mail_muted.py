import asyncio

from app.microagents import mail_importance as mi, mail_muted


def test_a_letter_a_rule_mutes_is_dropped_from_the_important(monkeypatch):
    async def fake_run(name, module, given):
        if name == mi.IMPORTANCE:
            return {"status": "ok", "output": {"important": [1, 2]}}
        return {"status": "ok", "output": {"rule": 1 if "Anthropic" in given["from"] else 0}}

    monkeypatch.setattr("app.plugins.voice_api._run_local_microagent", fake_run)
    letters = [{"from": "Anthropic <a@mail.anthropic.com>", "subject": "x", "preview": ""},
               {"from": "USCIS", "subject": "y", "preview": ""}]
    assert asyncio.run(mi.important_numbers(["never report Anthropic"], letters)) == {2}


def test_unjudgeable_keeps_the_verdict(monkeypatch):
    async def broken(name, module, given):
        raise RuntimeError("down")

    monkeypatch.setattr("app.plugins.voice_api._run_local_microagent", broken)
    assert asyncio.run(mail_muted.is_muted(["r"], {"from": "a"})) is False
