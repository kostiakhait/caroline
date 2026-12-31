"""Two SIMs in one phone (2026-12-17): a text goes from the SIM named by its number, or from the SIM the conversation
is on; threads carry the number of their SIM.
Run: python -m pytest test_companion_sims.py -q"""
import asyncio

from app.plugins import companion_api as api
from app.plugins import companion_plugin as plugin
from app.plugins import companion_sms_store as store_mod

PHONE = {
    "deviceId": "d1", "phoneNumber": "+19198054708", "model": "SM-S916U", "online": True, "lastSeenAt": 0,
    "sims": [
        {"subId": 1, "slot": 0, "number": "+1 919 805-4708", "carrier": "T-Mobile", "name": None, "defaultSms": True},
        {"subId": 2, "slot": 1, "number": "9199170204", "carrier": "AT&T", "name": None, "defaultSms": False},
    ],
}


def _devices(monkeypatch, devices):
    async def listed():
        return [dict(d) for d in devices]
    monkeypatch.setattr(api, "list_devices", listed)
    monkeypatch.setattr(plugin, "list_devices", listed)


def test_a_sim_number_resolves_to_its_phone_and_sim(monkeypatch):
    _devices(monkeypatch, [PHONE])
    second = asyncio.run(api.resolve_device("(919) 917-0204"))
    assert second["deviceId"] == "d1" and second["sim"]["subId"] == 2
    first = asyncio.run(api.resolve_device("919-805-4708"))
    assert first["sim"]["subId"] == 1


def test_an_old_app_without_sims_still_resolves_by_its_number(monkeypatch):
    _devices(monkeypatch, [{**PHONE, "sims": []}])
    device = asyncio.run(api.resolve_device("+1 919 805 4708"))
    assert device["deviceId"] == "d1" and "sim" not in device


def test_the_reply_goes_from_the_sim_the_conversation_is_on(monkeypatch, tmp_path):
    _devices(monkeypatch, [PHONE])
    store = store_mod._empty_store()
    store_mod.merge_messages(store, "d1", "+19198054708", [
        {"threadId": "7", "address": "+12063533568", "body": "old", "date": 1, "type": "inbox", "read": True, "subId": 1, "simNumber": "+1 919 805-4708"},
        {"threadId": "7", "address": "(206) 353-3568", "body": "new", "date": 2, "type": "inbox", "read": False, "subId": 2, "simNumber": "9199170204"},
    ])
    monkeypatch.setattr(plugin, "load_store", lambda _ws: store)
    device = asyncio.run(plugin._sending_device(None, "2063533568"))
    assert device["sim"]["subId"] == 2
    named = asyncio.run(plugin._sending_device("+1 919 805 4708", "2063533568"))
    assert named["sim"]["subId"] == 1   # a number the user named wins over the conversation's SIM

    thread = store_mod.list_threads(store, "d1")[0]
    assert thread["phoneNumber"] == "9199170204"
    assert [t["snippet"] for t in store_mod.list_threads(store, "d1", sub_id=1)] == ["old"]


def test_send_puts_the_sim_into_the_phone_request(monkeypatch, tmp_path):
    seen = {}

    async def run_operation(ws, tab, request_path, result_path, payload, label, progress, op_id):
        seen.update(payload)
        return {"ok": True}

    async def done(*_a):
        return None

    monkeypatch.setattr(api, "run_operation", run_operation)
    monkeypatch.setattr(api, "_finish_and_cleanup", done)
    asyncio.run(api.send_sms(str(tmp_path), "1", "d1", "+12063533568", "hi", None, 2))
    assert seen == {"to": "+12063533568", "text": "hi", "subId": 2}
    seen.clear()
    asyncio.run(api.send_sms(str(tmp_path), "1", "d1", "+12063533568", "hi again", None))
    assert "subId" not in seen


def test_a_new_text_note_names_the_sim_it_came_to():
    note = api.sms_note("d1", "+19198054708", {"address": "+12063533568", "body": "yes", "date": 1, "threadId": "7", "simNumber": "9199170204"})
    assert '(9199170204)' in note and 'fromNumber="9199170204"' in note


def test_a_received_text_is_told_as_the_phones_send_it(monkeypatch):
    """The companion app and RoCat's phone bridge send type "inbox" for a received text (2026-12-30: compared with "1",
    no new text was ever told); a sent one is not told, nor anything on the first sync of a device."""
    told = []
    monkeypatch.setattr(api, "_on_new_sms", told.append)
    store = {"devices": {}}
    first = {"messages": [{"threadId": "1", "address": "5551234", "body": "old", "date": 1, "type": "inbox", "read": True}]}
    assert api._merge_sms_response(store, "d1", "+19198054708", None, first)
    assert told == []
    later = {"messages": [
        {"threadId": "1", "address": "5551234", "body": "hello", "date": 2, "type": "inbox", "read": False},
        {"threadId": "1", "address": "5551234", "body": "mine", "date": 3, "type": "sent", "read": True},
        {"threadId": "2", "address": "5559876", "body": "raw", "date": 4, "type": "1", "read": False},
    ]}
    assert api._merge_sms_response(store, "d1", "+19198054708", 1, later)
    assert len(told) == 2 and "hello" in told[0] and "raw" in told[1]
