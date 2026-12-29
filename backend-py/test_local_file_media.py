"""A picture or a video a chat link points to is shown in the chat and in a RoCat tab (2026-12-29): /api/local-file streams
it from disk with Range requests, and download=1 still saves it under its own name.
Run: python -m pytest test_local_file_media.py -q"""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app, base_url="http://127.0.0.1")


def test_a_video_is_served_in_ranges(client, tmp_path):
    f = tmp_path / "clip one.mp4"
    f.write_bytes(bytes(range(256)) * 40)
    r = client.get("/api/local-file", params={"path": str(f).replace("\\", "/")}, headers={"Range": "bytes=10-19"})
    assert r.status_code == 206
    assert r.content == (bytes(range(256)) * 40)[10:20]
    assert r.headers["content-type"].startswith("video/mp4")
    assert "attachment" not in r.headers.get("content-disposition", "")


def test_a_picture_is_shown_whole_and_downloaded_by_name(client, tmp_path):
    f = tmp_path / "лист 1.jpg"
    f.write_bytes(b"\xff\xd8\xff" + b"x" * 100)
    shown = client.get("/api/local-file", params={"path": "file:///" + str(f).replace("\\", "/")})
    assert shown.status_code == 200 and shown.content == f.read_bytes()
    assert shown.headers["content-type"].startswith("image/jpeg")
    saved = client.get("/api/local-file", params={"path": str(f), "download": 1})
    assert saved.status_code == 200 and saved.content == f.read_bytes()
    assert "attachment" in saved.headers["content-disposition"]
    assert "%D0%BB%D0%B8%D1%81%D1%82" in saved.headers["content-disposition"]
