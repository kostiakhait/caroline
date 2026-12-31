"""Her settings in a browser tab of their own (chat.html?view=settings&tab=settings): the backend answers the window's settings
requests and makes no chat session for it (main.py SETTINGS_TAB_ID)."""
import pytest


def test_the_settings_tab_is_answered_and_starts_no_session(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from app import main

    monkeypatch.setattr(main, "WORKSPACE_DIR", str(tmp_path))
    main.sessions.clear()

    async def no_rejection():
        return None

    monkeypatch.setattr(main, "_websocket_rejection", lambda _ws: no_rejection())

    def until(ws, request_id):
        while True:
            event = ws.receive_json()
            if event.get("requestId") == request_id:
                return event

    with TestClient(main.app).websocket_connect("/?tab=" + main.SETTINGS_TAB_ID) as ws:
        ws.send_json({"type": "user_message", "text": "hello", "attachments": []})     # no conversation here: ignored
        ws.send_json({"type": "control_request", "op": "continuous_dialogue_get", "requestId": "c"})
        answer = until(ws, "c")
        assert answer["type"] == "control_response" and answer["op"] == "continuous_dialogue_get"
    assert main.sessions == {}
