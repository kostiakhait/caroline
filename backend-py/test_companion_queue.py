"""Abandoned lookups leave the phone's queue in one write; a live request and its answer stay.
Run: python -m pytest test_companion_queue.py -q"""
import asyncio
import time

from app.plugins import companion_api as api


def test_purge_keeps_only_what_somebody_waits_for(tmp_path, monkeypatch):
    later, earlier = int((time.time() + 600) * 1000), int((time.time() - 600) * 1000)
    base = "devices/d1/contacts"
    legacy = {f"old{i}": {"op": "list", "status": "accepted"} for i in range(15000)}
    store = {
        f"{base}/requests": {**legacy, "expired": {"op": "list", "status": "accepted", "expiresAt": earlier},
                             "live": {"op": "list", "status": "accepted", "expiresAt": later},
                             "asked": {"op": "search", "query": "x"}},
        f"{base}/responses": {"old1": [], "live": [1], "orphan": []},
    }
    writes: list = []

    async def devices():
        return [{"deviceId": "d1"}]

    async def get_all(path):
        assert not path.endswith("responses"), "the answers are never downloaded as a whole"
        return dict(store.get(path, {}))

    async def get(path):
        parent, key = path.rsplit("/", 1)
        return store.get(parent, {}).get(key)

    async def call(command, **extra):
        writes.append((command, extra["path"]))
        store[extra["path"]] = extra["value"]
        return {}

    monkeypatch.setattr(api, "list_devices", devices)
    monkeypatch.setattr(api, "get_all_mine", get_all)
    monkeypatch.setattr(api, "get_mine", get)
    monkeypatch.setattr(api, "_call", call)

    assert asyncio.run(api.purge_abandoned_lookups(str(tmp_path))) == 15001
    assert set(store[f"{base}/requests"]) == {"live", "asked"}
    assert store[f"{base}/responses"] == {"live": [1]}
    assert writes.count(("var:setAllMine", f"{base}/requests")) == 1
