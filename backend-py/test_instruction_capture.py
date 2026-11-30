"""Standing rules are stored by code from the user's messages, and once from the past logs."""

import asyncio

from app import dialogue_log
from app import instruction_capture as ic
from app import instruction_memory as im
from app.microagents import instruction_detect as det
from app.plugins import instruction_memory_plugin


def _fake(monkeypatch, answers):
    seen = []

    async def detect(message, context, stored):
        seen.append((message, context, stored))
        return answers.pop(0)

    monkeypatch.setattr(ic, "_detect", detect)
    return seen


def test_tools_are_always_loaded():
    assert instruction_memory_plugin.PLUGIN.always_loaded


def test_verify():
    given = {"stored": [{"id": "abc", "text": "x"}]}
    assert det.verify_detect(given, {"rules": []}) is None
    assert det.verify_detect(given, {"rules": [{"text": "r", "same_as": "abc"}]}) is None
    assert det.verify_detect(given, {"rules": [{"text": "r", "same_as": "zzz"}]})
    assert det.verify_detect(given, {"rules": [{"text": " "}]})
    assert "id abc: x" in det.prompt_detect({"message": "m", "context": "", "stored": given["stored"]}, None)


def test_capture_stores_and_a_repeat_in_other_words_raises_it(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _fake(monkeypatch, [[{"text": "Never report newsletters", "same_as": "", "strength": "normal"}]])
    kept, pushed = asyncio.run(ic.capture(ws, "1", "never report newsletters"))
    assert [i.text for i in kept] == ["Never report newsletters"] and not pushed and kept[0].priority == 3
    first = kept[0].id
    _fake(monkeypatch, [[{"text": "I asked you not to mention newsletters", "same_as": first, "strength": "broken"}]])
    kept, _ = asyncio.run(ic.capture(ws, "1", "again?!"))
    assert kept[0].id == first and kept[0].priority == 5 and kept[0].use_count == 2
    assert len(im.load_instructions(ws)) == 1


def test_capture_of_a_plain_request_or_a_failure_stores_nothing(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _fake(monkeypatch, [[], None])
    assert asyncio.run(ic.capture(ws, "1", "send it")) == ([], [])
    assert asyncio.run(ic.capture(ws, "1", "never mind that")) == ([], [])
    assert not im.load_instructions(ws)


def test_migration_reads_every_tab_once(tmp_path, monkeypatch):
    ws = str(tmp_path)
    dialogue_log.append(ws, "1", dialogue_log.USER, "never do A")
    dialogue_log.append(ws, "1", dialogue_log.ASSISTANT, "ok")
    dialogue_log.append(ws, "2", dialogue_log.USER, "always do B")
    seen = _fake(monkeypatch, [[{"text": "never do A", "same_as": "", "strength": "normal"}]])
    found = asyncio.run(ic.migrate(ws))
    assert [i.text for i in found] == ["never do A"]
    assert "never do A" in seen[0][0] and "always do B" in seen[0][0] and "ok" not in seen[0][0]
    assert asyncio.run(ic.migrate(ws)) == [] and len(seen) == 1


def test_migration_that_could_not_run_is_tried_again(tmp_path, monkeypatch):
    ws = str(tmp_path)
    dialogue_log.append(ws, "1", dialogue_log.USER, "never do A")
    _fake(monkeypatch, [None])
    assert asyncio.run(ic.migrate(ws)) is None and ic.migration_pending(ws)


def test_a_rule_about_notifications_sets_the_policy_and_goes_with_the_rule(tmp_path):
    from app import notification_policy as np

    ws = str(tmp_path)
    rule = {"text": "never retell my chats", "same_as": "", "strength": "normal",
            "notify": {"mode": "silent", "service": "telegram", "account": "owner", "chat": ""}}
    assert det.verify_detect({"stored": []}, {"rules": [rule]}) is None
    kept, _ = ic.store(ws, [rule])
    assert np.load(ws)["entries"][0]["mode"] == np.SILENT
    im.forget_instruction(ws, kept[0].id)
    assert not np.load(ws)["entries"]
