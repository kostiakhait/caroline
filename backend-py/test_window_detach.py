"""A hosted (RoCat) secretary tab's session outlives its window; a constructor tab's, and any tab outside RoCat, ends with it."""
import pytest

pytest.importorskip("fastapi")
from starlette.testclient import TestClient

from app import main, tab_profile


class FakeSession:
    instances = []

    def __init__(self, tab_id, workspace_dir, send, headless=False, **kw):
        self.tab_id, self.send, self.ended, self.window_detached = tab_id, send, False, False
        self.disposed = 0
        FakeSession.instances.append(self)

    async def start(self): pass
    async def _publish_status(self): pass
    def dispose(self): self.disposed += 1; self.ended = True
    def inject_proactive(self, *a, **k): pass
    def stop(self): pass


@pytest.fixture
def client(monkeypatch):
    FakeSession.instances.clear()
    main.sessions.clear(); main._window_links.clear()
    monkeypatch.setattr(main, "ChatSession", FakeSession)
    monkeypatch.setattr(main, "_websocket_rejection", lambda ws: _none())
    return TestClient(main.app)


async def _none():
    return None


def _open_close(client, query):
    with client.websocket_connect("/?" + query):
        pass


def test_hosted_secretary_session_survives_and_is_reattached(client, monkeypatch):
    monkeypatch.setenv("CAROLINE_HOSTED", "1")
    _open_close(client, "tab=7")
    s = FakeSession.instances[0]
    assert main.sessions["7"] is s and s.disposed == 0 and s.window_detached
    _open_close(client, "tab=7")
    assert len(FakeSession.instances) == 1 and s.disposed == 0       # the same session took the new window


def test_not_hosted_session_ends_with_window(client, monkeypatch):
    monkeypatch.delenv("CAROLINE_HOSTED", raising=False)
    _open_close(client, "tab=7")
    assert "7" not in main.sessions and FakeSession.instances[0].disposed == 1


def test_hosted_constructor_session_ends_with_window(client, monkeypatch):
    monkeypatch.setenv("CAROLINE_HOSTED", "1")
    _open_close(client, "tab=8&profile=constructor")
    assert "8" not in main.sessions and FakeSession.instances[0].disposed == 1


def test_hosted_new_window_while_old_is_open_takes_the_same_session(client, monkeypatch):
    monkeypatch.setenv("CAROLINE_HOSTED", "1")
    with client.websocket_connect("/?tab=7"):
        s = FakeSession.instances[0]
        with client.websocket_connect("/?tab=7"):
            assert len(FakeSession.instances) == 1 and s.disposed == 0 and main.sessions["7"] is s
    assert s.disposed == 0 and main.sessions["7"] is s
