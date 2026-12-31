"""Local tabs and the tabs of the account's other machines (app/remote_tabs.py, companion_api's machines/<id>/): two machines,
one server. A remote tab is the other machine's: what is typed goes there, what it says comes back, its mode, name and
closing are done by it; a machine always keeps one tab."""

import asyncio
import json

import pytest

from app import machine, remote_tabs
from app.plugins import companion_api as api


@pytest.fixture
def server(monkeypatch):
    store: dict = {}

    def copy(v):
        return json.loads(json.dumps(v))

    async def get_mine(path):
        return copy(store[path]) if path in store else None

    async def set_mine(path, value):
        store[path] = copy(value)

    async def delete_mine(path):
        store.pop(path, None)

    async def get_all_mine(path=""):
        prefix = path + "/"
        return {k[len(prefix):]: copy(v) for k, v in store.items() if k.startswith(prefix) and "/" not in k[len(prefix):]}

    async def list_mine(path=""):
        prefix = path + "/"
        return sorted({k[len(prefix):].split("/", 1)[0] for k in store if k.startswith(prefix) and "/" in k[len(prefix):]})

    for name, fn in (("get_mine", get_mine), ("set_mine", set_mine), ("delete_mine", delete_mine),
                     ("get_all_mine", get_all_mine), ("list_mine", list_mine)):
        monkeypatch.setattr(api, name, fn)
    monkeypatch.setattr(api, "_desktop_settings_tab_list", lambda: None)
    monkeypatch.setattr(api, "_tab_list_desired", None)
    monkeypatch.setattr(api, "_info_published", None)
    monkeypatch.setattr(api, "_tab_list_published_at", None)
    monkeypatch.setattr(api, "_tab_list_listeners", [])
    monkeypatch.setattr(remote_tabs, "_listeners", [])
    monkeypatch.setattr(remote_tabs, "_shown", None)
    remote_tabs._machines.clear()
    return store


@pytest.fixture
def two(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    return str(a), str(b)


def details(states=None):
    async def get(ids):
        return {i: {"mode": "claude", "available": {"claude": True, "sw": True, "openai": False},
                    "state": (states or {}).get(i, "ready"), "reason": ""} for i in ids}
    return get


def use(ws, tabs):
    """The machine `ws` is the one running (companion_api holds one machine's list at a time, as one process does)."""
    api._tab_list_desired = None
    api._info_published = None
    api._tab_list_published_at = None
    api.request_tab_list_publish(ws, tabs)


def publish(ws, tabs, states=None):
    use(ws, tabs)
    asyncio.run(api._sync_machine_info(ws, details(states)))


def test_each_machine_publishes_its_own_tabs_and_sees_the_others_with_their_lamps(server, two):
    a, b = two
    publish(a, [{"id": "1", "name": "Работа"}, {"id": "2", "name": "Гранты"}], {"2": "working"})
    publish(b, [{"id": "1", "name": "Тест"}])
    assert remote_tabs.info_key(machine.machine_id(a)) in server and remote_tabs.info_key(machine.machine_id(b)) in server
    assert "tabs_list" not in server and not any(k.startswith("tabs/") for k in server)

    asyncio.run(remote_tabs.refresh(b))
    [m] = remote_tabs.directory()
    assert m["machine"] == machine.machine_id(a) and m["online"]
    assert [(t["name"], t["lamp"], t["closable"]) for t in m["tabs"]] == [("Работа", "green", True), ("Гранты", "green-blink", True)]
    assert m["tabs"][0]["id"] == remote_tabs.remote_id(machine.machine_id(a), "1")


def test_a_machine_not_heard_from_for_two_refreshes_is_not_online_and_its_lamps_are_yellow(server, two):
    a, b = two
    publish(a, [{"id": "1", "name": "Работа"}])
    asyncio.run(remote_tabs.refresh(b))
    seen = remote_tabs.machine_info(machine.machine_id(a))["seen"]
    later = seen + int(remote_tabs.online_for_s() * 1000) + 1
    [m] = remote_tabs.directory(at_ms=later)
    assert not m["online"] and m["tabs"][0]["lamp"] == "yellow"


def test_what_is_typed_in_a_remote_tab_reaches_that_machines_tab_and_its_answer_comes_back(server, two):
    a, b = two
    me_a = machine.machine_id(a)
    publish(a, [{"id": "1", "name": "Работа"}])
    asyncio.run(remote_tabs.refresh(b))

    sent: list = []

    async def to_window(event):
        sent.append(event)

    async def local(_data):
        return {"type": "control_response", "ok": True}

    window = remote_tabs.RemoteWindow(b, remote_tabs.remote_id(me_a, "1"), to_window, local, 0)
    asyncio.run(window.handle({"type": "control_request", "op": "get_history", "requestId": "r1"}))
    assert json.loads(sent[-1]["stdout"]) == [] and sent[-1]["requestId"] == "r1"
    asyncio.run(window.handle({"type": "user_message", "text": "Привет", "attachments": []}))

    # machine A takes it from its inbox, as a message of its tab 1
    got: list = []
    asyncio.run(api._drain_inbox(a, lambda tab, text, _atts: got.append((tab, text)) or True, ["1"], lambda _t: None))
    assert got == [("1", "Привет")]
    assert not any("/inbox/" in k for k in server)

    # A's window shows the conversation; B's window gets only the answer (what was typed there it has already)
    api.save_visible_transcript(a, "1", [{"role": "user", "text": "Привет", "ts": 1}, {"role": "assistant", "text": "Здравствуйте", "ts": 2}])
    asyncio.run(api._sync_history(a, lambda: ["1"], lambda tab: api.load_visible_transcript(a, tab)))
    sent.clear()
    asyncio.run(window.tick())
    texts = [e["message"]["message"]["content"][0]["text"] for e in sent if e.get("type") == "sdk_message" and e["message"]["type"] == "assistant"]
    assert texts == ["Здравствуйте"]
    assert not [e for e in sent if e.get("type") == "user_message_echo"]
    sent.clear()
    asyncio.run(window.tick())
    assert not [e for e in sent if e.get("type") == "sdk_message"], "nothing twice"


def test_a_message_from_the_phone_shows_in_the_remote_window_as_the_owners_message(server, two):
    a, b = two
    me_a = machine.machine_id(a)
    publish(a, [{"id": "1", "name": "Работа"}])
    asyncio.run(remote_tabs.refresh(b))
    sent: list = []

    async def to_window(event):
        sent.append(event)

    window = remote_tabs.RemoteWindow(b, remote_tabs.remote_id(me_a, "1"), to_window, None, 0)
    asyncio.run(window.handle({"type": "control_request", "op": "get_history"}))
    api.save_visible_transcript(a, "1", [{"role": "user", "text": "С телефона", "ts": 5}])
    asyncio.run(api._sync_history(a, lambda: ["1"], lambda tab: api.load_visible_transcript(a, tab)))
    asyncio.run(window.tick())
    assert [e["text"] for e in sent if e.get("type") == "user_message_echo"] == ["С телефона"]


def test_mode_rename_and_close_are_done_by_the_tabs_own_machine_and_its_last_tab_is_never_closed(server, two):
    a, b = two
    me_a = machine.machine_id(a)
    publish(a, [{"id": "1", "name": "Работа"}, {"id": "2", "name": "Гранты"}])
    asyncio.run(remote_tabs.refresh(b))
    tab2 = remote_tabs.remote_id(me_a, "2")

    assert asyncio.run(remote_tabs.command(b, tab2, {"op": "mode", "mode": "openai"})) is not None   # not available there
    assert asyncio.run(remote_tabs.command(b, tab2, {"op": "mode", "mode": "sw"})) is None
    assert asyncio.run(remote_tabs.command(b, tab2, {"op": "rename", "name": "Фонды"})) is None
    assert asyncio.run(remote_tabs.command(b, tab2, {"op": "close"})) is None

    use(a, [{"id": "1", "name": "Работа"}, {"id": "2", "name": "Гранты"}])
    done: list = []

    async def command(tab, msg):
        done.append((tab, msg["op"]))
        if msg["op"] == "rename":
            assert api.rename_tab(a, tab, msg["name"])
        if msg["op"] == "close":
            assert api.remove_tab(a, tab)
        return True

    asyncio.run(api._drain_inbox(a, lambda *_: True, ["1", "2"], lambda _t: None, command))
    assert done == [("2", "mode"), ("2", "rename"), ("2", "close")]
    assert api.current_tab_list(a) == [{"id": "1", "name": "Работа"}]
    assert not any("/inbox/" in k for k in server)

    # the machine's one tab left: closed neither from the other machine nor on the machine itself
    asyncio.run(api._sync_machine_info(a, details()))
    asyncio.run(remote_tabs.refresh(b))
    [m] = remote_tabs.directory()
    assert [(t["name"], t["closable"]) for t in m["tabs"]] == [("Работа", False)]
    assert asyncio.run(remote_tabs.command(b, remote_tabs.remote_id(me_a, "1"), {"op": "close"})) == "The last tab of a machine is not closed."
    assert not api.remove_tab(a, "1")


def test_a_rename_from_another_device_is_told_to_the_window_of_the_machine(server, two):
    a, _b = two
    use(a, [{"id": "1", "name": "Работа"}])
    told: list = []
    api.on_tab_list_change(lambda: told.append(api.current_tab_list(a)))
    assert api.rename_tab(a, "1", "Почта")
    assert told == [[{"id": "1", "name": "Почта"}]]


def test_the_strip_is_told_only_when_what_it_shows_changes(server, two):
    a, b = two
    told: list = []
    remote_tabs.on_change(lambda: told.append(1))
    publish(a, [{"id": "1", "name": "Работа"}])
    asyncio.run(remote_tabs.refresh(b))
    asyncio.run(remote_tabs.refresh(b))
    assert told == [1]
    publish(a, [{"id": "1", "name": "Работа"}], {"1": "working"})
    asyncio.run(remote_tabs.refresh(b))
    assert told == [1, 1]


def test_the_account_wide_keys_of_before_are_removed_once(server, two):
    a, _b = two
    server["tabs_list"] = [{"id": "1", "name": "Tab 1"}]
    server["tabs/1/history_v2"] = {"v": 2, "entries": []}
    server["tabs/1/status"] = {"state": "ready"}
    server["tabs/1/att/x1"] = {"name": "a.png"}
    server["tabs/1/inbox/m1"] = {"text": "old"}
    asyncio.run(api._remove_legacy_keys(a))
    assert not any(k == "tabs_list" or k.startswith("tabs/") for k in server)
    server["tabs_list"] = [{"id": "9"}]   # written later by a machine of the old version: left to that machine
    asyncio.run(api._remove_legacy_keys(a))
    assert "tabs_list" in server


def test_a_phone_is_named_as_its_owner_named_it(two, monkeypatch):
    """2026-12-30: a phone showed itself as "localhost" on the other devices."""
    a, _b = two
    monkeypatch.delenv("CAROLINE_DEVICE_NAME", raising=False)
    machine.machine_id(a)
    (machine.Path(a) / machine.FILE).write_text(json.dumps({"id": machine.machine_id(a), "host": "localhost"}), encoding="utf-8")
    assert machine.host(a) == "localhost"
    monkeypatch.setenv("CAROLINE_DEVICE_NAME", " Kostia's Pixel ")
    assert machine.host(a) == "Kostia's Pixel"
    assert api.machine_info(a, {})["host"] == "Kostia's Pixel"


def test_a_stopped_cleanup_goes_on_from_the_last_cleaned_tab(server, two, monkeypatch):
    """2026-12-30: 369 old tabs took 14 minutes, and a run that fell started again from the first one."""
    a, _b = two
    for i in ("1", "2", "3"):
        server[f"tabs/{i}/status"] = {"state": "ready"}
    real = api.get_all_mine
    asked: list = []

    async def failing(path=""):
        asked.append(path)
        if path == "tabs/2/att":
            raise TimeoutError()
        return await real(path)

    monkeypatch.setattr(api, "get_all_mine", failing)
    assert asyncio.run(api._remove_legacy_keys(a)) is False
    assert "tabs/1/status" not in server and "tabs/2/status" in server
    asked.clear()
    monkeypatch.setattr(api, "get_all_mine", real)

    async def counting(path=""):
        asked.append(path)
        return await real(path)

    monkeypatch.setattr(api, "get_all_mine", counting)
    assert asyncio.run(api._remove_legacy_keys(a)) is True
    assert not any(k.startswith("tabs/") for k in server)
    assert not any(p.startswith("tabs/1") for p in asked)   # the cleaned tab is not read again


def test_the_cleanup_does_not_hold_the_inbox_loop(server, two, monkeypatch):
    a, _b = two
    monkeypatch.setattr(api, "_legacy_task", None)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(_ws):
        started.set()
        await release.wait()
        return True

    monkeypatch.setattr(api, "_remove_legacy_keys", slow)
    monkeypatch.setattr(api, "is_logged_in", lambda: True)
    use(a, [{"id": "1", "name": "Работа"}])
    machine.machine_id(a)

    async def run():
        await api._inbox_loop_tick(a, lambda: [], lambda *_: True, lambda *_: None, details(), lambda _t: None)
        await asyncio.wait_for(started.wait(), 1)
        published = any(k.startswith("machines/") and k.endswith("/info") for k in server)
        release.set()
        await asyncio.sleep(0)
        return published

    assert asyncio.run(run())


def test_a_remote_tabs_window_is_the_bridge_to_its_machine_and_starts_no_session_here(server, two, monkeypatch):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from app import main

    a, b = two
    publish(a, [{"id": "1", "name": "Работа"}])
    use(b, [{"id": "1", "name": "Тест"}])
    asyncio.run(remote_tabs.refresh(b))
    monkeypatch.setattr(main, "WORKSPACE_DIR", b)
    main.sessions.clear()

    async def no_rejection():
        return None

    monkeypatch.setattr(main, "_websocket_rejection", lambda _ws: no_rejection())
    tab = remote_tabs.remote_id(machine.machine_id(a), "1")

    def until(ws, request_id):
        while True:
            event = ws.receive_json()
            if event.get("requestId") == request_id:
                return event

    with TestClient(main.app).websocket_connect("/?tab=" + tab) as ws:
        ws.send_json({"type": "control_request", "op": "get_history", "requestId": "h"})
        assert until(ws, "h")["ok"]
        ws.send_json({"type": "user_message", "text": "Привет", "attachments": []})
        ws.send_json({"type": "control_request", "op": "chat_mode_get", "requestId": "m"})
        mode = until(ws, "m")
        assert json.loads(mode["stdout"])["available"] == {"claude": True, "sw": True, "openai": False}
    assert main.sessions == {}
    assert [v["text"] for k, v in server.items() if "/inbox/" in k] == ["Привет"]

    response = asyncio.run(main.handle_control_request({"op": "tabs_directory_get", "requestId": "d"}))
    listed = json.loads(response["stdout"])
    assert listed["local"] == [{"id": "1", "name": "Тест"}]
    assert [t["id"] for m in listed["remote"] for t in m["tabs"]] == [tab]


def test_the_window_seq_keeps_an_older_list_from_being_taken(server, two):
    a, _b = two
    api.request_tab_list_publish(a, [{"id": "1"}], 4)
    api.request_tab_list_publish(a, [{"id": "1"}, {"id": "2"}], 3)
    assert api.tab_list_seq(a) == 4
