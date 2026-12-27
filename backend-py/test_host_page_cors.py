"""The host's page (chrome://caroline in RoCat) talks to /api/control from its own origin: its JSON POSTs come after a
CORS preflight. Seen 2026-12-27: the preflight got 405, nothing the page sent arrived, and a closed tab came back with
its conversation. Only the host's exact origins are answered; any other origin is still refused."""

import json

import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient  # noqa: E402

from app import main, memory_nudge, transcript_journal  # noqa: E402

HOST = "chrome://caroline"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CAROLINE_ALLOWED_ORIGINS", HOST)
    monkeypatch.setattr(main, "WORKSPACE_DIR", str(tmp_path))
    monkeypatch.setattr(memory_nudge, "unsaved_state", lambda _tab: False)   # no closing flush (a model turn) here
    main.sessions.clear()
    return TestClient(main.app, base_url="http://127.0.0.1")


def preflight(client, origin):
    return client.options("/api/control?tab=3", headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                                          "Access-Control-Request-Headers": "content-type"})


def test_the_host_pages_preflight_is_answered(client):
    r = preflight(client, HOST)
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == HOST
    assert "POST" in r.headers["access-control-allow-methods"]
    assert "Content-Type" in r.headers["access-control-allow-headers"]


def test_another_origin_is_still_refused(client):
    r = preflight(client, "https://evil.example")
    assert r.status_code == 403
    assert "access-control-allow-origin" not in r.headers
    r = client.post("/api/control", json={"op": "tabs_directory_get"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_closing_a_tab_from_the_host_page_clears_it(client):
    transcript_journal.append_entries(main.WORKSPACE_DIR, "3", [{"role": "user", "text": "Старый разговор", "ts": 1798400000000}])
    assert transcript_journal.read_entries(main.WORKSPACE_DIR, "3")
    r = client.post("/api/control?tab=3", json={"op": "close_tab", "tabId": "3", "name": "Tab 3"}, headers={"Origin": HOST})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == HOST   # the page reads the answer
    assert r.json()["ok"] is True
    assert json.loads(r.json()["stdout"]).get("id")            # archived
    assert transcript_journal.read_entries(main.WORKSPACE_DIR, "3") == []   # the tab with this number starts clean
