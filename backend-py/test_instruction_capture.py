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

    async def lasting(message, context, rule):
        return True

    monkeypatch.setattr(ic, "_detect", detect)
    monkeypatch.setattr(ic, "_lasting", lasting)
    return seen


def test_tools_are_always_loaded():
    assert instruction_memory_plugin.PLUGIN.always_loaded


def test_verify():
    given = {"stored": [{"id": "abc", "text": "x"}]}
    assert det.verify_detect(given, {"rules": []}) is None
    assert det.verify_detect(given, {"rules": [{"text": "r", "same_as": "abc", "notify": None, "applies": "future"}]}) is None
    assert det.verify_detect(given, {"rules": [{"text": "r", "same_as": "abc"}]})   # notify must always be decided
    assert det.verify_detect(given, {"rules": [{"text": "r", "same_as": "abc", "notify": {"mode": "loud"}}]})
    assert det.verify_detect(given, {"rules": [{"text": "r", "same_as": "zzz", "notify": None}]})
    assert det.verify_detect(given, {"rules": [{"text": " "}]})
    assert "id abc: x" in det.prompt_detect({"message": "m", "context": "", "stored": given["stored"]}, None)


def test_capture_stores_and_a_repeat_in_other_words_raises_it(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _fake(monkeypatch, [[{"text": "Never report newsletters", "same_as": "", "strength": "normal"}]])
    kept, pushed, _ = asyncio.run(ic.capture(ws, "1", "never report newsletters"))
    assert [i.text for i in kept] == ["Never report newsletters"] and not pushed and kept[0].priority == 3
    first = kept[0].id
    _fake(monkeypatch, [[{"text": "I asked you not to mention newsletters", "same_as": first, "strength": "broken"}]])
    kept, _, _ = asyncio.run(ic.capture(ws, "1", "again?!"))
    assert kept[0].id == first and kept[0].priority == 5 and kept[0].use_count == 2
    assert len(im.load_instructions(ws)) == 1


def test_capture_of_a_plain_request_or_a_failure_stores_nothing(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _fake(monkeypatch, [[], None])
    assert asyncio.run(ic.capture(ws, "1", "send it")) == ([], [], [])
    assert asyncio.run(ic.capture(ws, "1", "never mind that")) == ([], [], [])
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
            "notify": {"mode": "silent", "service": "telegram", "account": "owner", "chat": ""}, "applies": "future"}
    assert det.verify_detect({"stored": []}, {"rules": [rule]}) is None
    kept, _ = ic.store(ws, [rule])
    assert np.load(ws)["entries"][0]["mode"] == np.SILENT
    im.forget_instruction(ws, kept[0].id)
    assert not np.load(ws)["entries"]


def test_rules_stored_without_a_notify_decision_are_decided_once(tmp_path, monkeypatch):
    """2026-12-01: "never retell my Telegram" was stored by the migration with no notify decision, and the gate kept
    passing every Telegram message on. Each such rule is asked once, alone; a rule that could not be judged waits."""
    from app import notification_policy as np

    ws = str(tmp_path)
    retell, unrelated = im.add_instruction(ws, "Never retell me my Telegram")[0], im.add_instruction(ws, "Write short")[0]
    answers = {
        "Never retell me my Telegram": [{"text": "x", "same_as": "", "strength": "normal",
                                         "notify": {"mode": "silent", "service": "Telegram", "account": "owner", "chat": ""}}],
        "Write short": None,     # the detector could not run: tried again next time
    }
    seen = []

    async def detect(message, context, stored):
        seen.append(message)
        return answers[message]

    monkeypatch.setattr(ic, "_detect", detect)
    assert asyncio.run(ic.reconcile_notify(ws)) == 1
    entry = np.load(ws)["entries"][0]
    assert (entry["mode"], entry["service"], entry["account"]) == (np.SILENT, "telegram", "owner")
    assert np.mode_for(ws, "[New Telegram DM in the owner's Telegram account, from \"A\"", "telegram", "owner") == np.SILENT
    answers["Write short"] = [{"text": "x", "same_as": "", "strength": "normal", "notify": None}]
    seen.clear()
    assert asyncio.run(ic.reconcile_notify(ws)) == 1 and seen == ["Write short"]
    assert asyncio.run(ic.reconcile_notify(ws)) == 0
    assert retell.id != unrelated.id


def test_a_one_off_instruction_is_not_stored_and_a_taken_back_rule_is_forgotten(tmp_path, monkeypatch):
    ws = str(tmp_path)
    rule, _evicted, _repeated = im.add_instruction(ws, "send it from your name with a copy to me")
    _fake(monkeypatch, [
        [{"text": "leave out the prices", "same_as": "", "strength": "normal", "applies": "this_task"}],
        [{"text": "not a permanent rule", "same_as": rule.id, "strength": "normal", "applies": "withdrawn"}],
    ])
    assert asyncio.run(ic.capture(ws, "1", "leave out the prices")) == ([], [], [])
    assert [i.id for i in im.load_instructions(ws)] == [rule.id]
    kept, pushed, gone = asyncio.run(ic.capture(ws, "1", "that is not a permanent rule"))
    assert not kept and not pushed and [i.id for i in gone] == [rule.id]
    assert not im.load_instructions(ws)


def test_every_rule_says_how_long_it_holds():
    base = {"text": "r", "same_as": "", "notify": None}
    assert det.verify_detect({"stored": []}, {"rules": [base]})
    assert det.verify_detect({"stored": []}, {"rules": [{**base, "applies": "withdrawn"}]})
    assert det.verify_detect({"stored": []}, {"rules": [{**base, "applies": "this_task"}]}) is None


def test_a_rule_the_second_opinion_rejects_is_not_stored(tmp_path, monkeypatch):
    ws = str(tmp_path)
    _fake(monkeypatch, [[{"text": "send it with a copy to me", "same_as": "", "strength": "normal", "applies": "future"}]])

    async def one_task(message, context, rule):
        return False

    monkeypatch.setattr(ic, "_lasting", one_task)
    assert asyncio.run(ic.capture(ws, "1", "send it with a copy to me")) == ([], [], [])
    assert not im.load_instructions(ws)
