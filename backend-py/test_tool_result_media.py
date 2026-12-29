"""A tool result's pictures reach the model as pictures, never as encoded text, and no internal note can
outgrow a compacted context (2026-12-11: a background screenshot's 1.1M-character base64 went into one
internal turn and compacted a session 88 times). Run: python -m pytest test_tool_result_media.py -q"""

import asyncio
import base64

from app import operations, session_context
from app.plugins.loader import _envelope_to_mcp_response

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 40).decode()


def test_split_media_takes_every_kind_of_picture_out():
    value = {"image_base64": PNG, "mime_type": "image/png", "text": "{}",
             "nested": {"dataUrl": "data:image/jpeg;base64," + PNG},
             "content": [{"type": "image", "data": PNG, "mimeType": "image/webp"}],
             "blob": "A" * 5000}
    stripped, images = operations.split_media(value)
    assert [i["mimeType"] for i in images] == ["image/png", "image/jpeg", "image/webp"]
    assert all(i["data"] == PNG for i in images)
    assert PNG not in str(stripped) and "A" * 2000 not in str(stripped)
    assert "5000 characters of encoded data left out" in str(stripped)


def test_a_plain_result_is_unchanged():
    value = {"text": "ok", "n": 3, "items": ["a", "b"]}
    assert operations.split_media(value) == (value, [])


def test_check_operation_status_returns_the_picture_as_an_image_block():
    async def scenario():
        op = operations.REGISTRY.create("viewer_screenshot", tab_id=None)
        op.status = "done"
        op.result = {"image_base64": PNG, "mime_type": "image/png", "text": '{"width": 1280}'}
        return await operations.check_operation_status.handler({"operation_id": op.id})

    reply = asyncio.run(scenario())
    text, image = reply["content"]
    assert 'width' in text["text"] and '1280' in text["text"] and PNG not in text["text"]
    assert image == {"type": "image", "data": PNG, "mimeType": "image/png"}


def test_the_completion_notice_attaches_the_picture(monkeypatch):
    calls = []
    monkeypatch.setattr(session_context, "_inject_proactive_by_tab", {})
    token = session_context.set_inject_proactive(lambda text, attachments=None: calls.append((text, attachments)) or True)
    try:
        op = operations.REGISTRY.create("viewer_screenshot", tab_id=None)
        op.status = "done"
        op.result = {"image_base64": PNG, "mime_type": "image/png", "text": "shot"}
        operations._notify_operation_completed("ferret_editor", op)
    finally:
        session_context._current_inject_proactive.reset(token)
    (text, attachments), = calls
    assert PNG not in text and len(text) < 5000 and "attached" in text
    assert attachments == [{"name": f"viewer_screenshot-{op.id[:8]}-1.png", "mimeType": "image/png", "dataBase64": PNG}]


def test_a_notice_without_pictures_keeps_the_one_argument_call(monkeypatch):
    calls = []
    token = session_context.set_inject_proactive(lambda text: calls.append(text) or True)
    try:
        op = operations.REGISTRY.create("slow_tool", tab_id=None)
        op.status = "done"
        op.result = {"text": "ok"}
        operations._notify_operation_completed("x", op)
    finally:
        session_context._current_inject_proactive.reset(token)
    assert len(calls) == 1 and "'ok'" in calls[0]


def test_loader_fallback_sends_a_nested_picture_as_an_image():
    reply = _envelope_to_mcp_response({"operation_id": "o", "status": "done",
                                       "result": {"shot": {"dataUrl": "data:image/png;base64," + PNG}}})
    assert PNG not in reply["content"][0]["text"]
    assert reply["content"][1] == {"type": "image", "data": PNG, "mimeType": "image/png"}


def test_a_long_internal_note_is_cut_and_saved_whole(tmp_path):
    text = "word " * 30000 + "data:image/png;base64," + PNG
    capped = operations.cap_internal_text(text, str(tmp_path))
    assert len(capped) < operations.INTERNAL_TEXT_MAX_CHARS + 500 and PNG not in capped
    saved = next((tmp_path / "uploads").glob("internal-note-*.txt"))
    assert str(saved) in capped and saved.read_text(encoding="utf-8") == text


def test_a_short_internal_note_is_kept():
    assert operations.cap_internal_text("[Internal: hello]") == "[Internal: hello]"
