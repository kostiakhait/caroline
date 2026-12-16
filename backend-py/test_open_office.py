"""Documents open in the cloud OnlyOffice by default, not in a program of the system.
Run: python -m pytest test_open_office.py -q"""

import asyncio

from app import session_context
from app.plugins import files_plugin, viewer_plugin


def _run(tmp_path, monkeypatch, name, **args):
    sent, started = [], []

    async def prepare(path):
        return {"documentUrl": "u", "key": "k", "editable": True}, "caroline_docs/x"

    async def send(event):
        sent.append(event)

    monkeypatch.setattr(viewer_plugin, "prepare_office_edit_session", prepare)
    monkeypatch.setattr(viewer_plugin, "register_window", lambda *a, **k: None)
    monkeypatch.setattr(viewer_plugin, "get_current_topic", lambda *a, **k: None)
    monkeypatch.setattr(files_plugin, "open_file_with_default_app", started.append)
    f = tmp_path / name
    f.write_bytes(b"x")

    async def go():
        session_context.set_send(send)
        return await files_plugin.open_file({"path": str(f), **args}, None)

    return asyncio.run(go()), sent, started


def test_a_document_opens_in_onlyoffice(tmp_path, monkeypatch):
    for name in ("r.docx", "t.XLSX", "d.pdf"):
        result, sent, started = _run(tmp_path, monkeypatch, name)
        assert not result.get("is_error") and not started
        assert [e["type"] for e in sent] == ["open_office_editor"]
        request = viewer_plugin.take_viewer_request(sent[0]["requestId"])
        assert request["remotePath"] == "caroline_docs/x" and request["path"].endswith(name)


def test_the_system_program_when_asked_or_not_a_document(tmp_path, monkeypatch):
    for name, args in (("r.docx", {"system_app": True}), ("v.mp4", {})):
        _, sent, started = _run(tmp_path, monkeypatch, name, **args)
        assert not sent and len(started) == 1
