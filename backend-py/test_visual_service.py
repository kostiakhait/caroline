"""The visual-mode service of her backend with a stand-in bridge (a script that speaks XcfaBridge's JSON-lines protocol).
Run: python -m pytest test_visual_service.py -q"""
import asyncio
import base64
import hashlib
import sys
from pathlib import Path

import pytest

from app import visual_service, workspace_dir

STAND_IN = r'''
import json, sys, pathlib
for line in sys.stdin:
    m = json.loads(line)
    if m["cmd"] == "configure":
        rest = pathlib.Path(m["modelPath"]).with_suffix(".png"); rest.write_bytes(b"PNG")
        print(json.dumps({"event": "ready", "prepMs": 5, "rest": str(rest)}), flush=True)
    elif m["cmd"] == "render":
        if m["id"].startswith("bad"):
            print(json.dumps({"event": "rendered", "id": m["id"], "ok": False, "error": "boom"}), flush=True)
        else:
            pathlib.Path(m["out"]).write_bytes(b"WEBM" + pathlib.Path(m["audio"]).read_bytes())
            print(json.dumps({"event": "rendered", "id": m["id"], "ok": True, "durationS": 1.5, "out": m["out"]}), flush=True)
    elif m["cmd"] == "quit":
        break
'''


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_dir, "WORKSPACE_DIR", str(tmp_path / "ws"))
    script = tmp_path / "bridge.py"
    script.write_text(STAND_IN, encoding="utf-8")
    monkeypatch.setenv("CAROLINE_XCFA_BRIDGE", str(script))
    monkeypatch.setattr(visual_service, "bridge_command", lambda: [sys.executable, str(script)])
    monkeypatch.setenv("CAROLINE_MODELS_DIR", str(tmp_path / "models"))
    return visual_service.VisualService()


def run(coro):
    return asyncio.run(coro)


def test_configure_render_clip_and_rest(svc, tmp_path):
    model = tmp_path / "A.fxa"
    model.write_bytes(b"m")

    async def go():
        assert (await svc.configure(None))["ok"] is False
        assert (await svc.configure(str(tmp_path / "missing.fxa")))["ok"] is False
        assert (await svc.configure(str(model)))["ok"] is True
        r = await svc.render("tts-1", base64.b64encode(b"AUDIO").decode())
        assert r["ok"] and r["clipUrl"] == "/api/visual/clip/tts-1.webm" and r["durationS"] == 1.5
        assert svc.clip_path("tts-1.webm").read_bytes() == b"WEBMAUDIO"
        assert svc.rest_path().read_bytes() == b"PNG"
        bad = await svc.render("bad-1", base64.b64encode(b"x").decode())
        assert bad == {"ok": False, "error": "boom"}
        await svc.close()
    run(go())
    assert svc.clip_path("../x.webm") is None and svc.clip_path("nope.webm") is None


def test_render_before_configure_is_refused_quickly(svc, monkeypatch):
    monkeypatch.setattr(visual_service, "READY_WAIT_S", 0.2)
    assert run(svc.render("a", "QQ==")) == {"ok": False, "error": "the model is not warm"}


def test_without_a_bridge_visual_mode_stays_off(svc, monkeypatch, tmp_path):
    monkeypatch.setattr(visual_service, "bridge_command", lambda: None)
    model = tmp_path / "A.fxa"
    model.write_bytes(b"m")
    assert "stays off" in run(svc.configure(str(model)))["error"]


def test_model_download_checks_the_hash_and_removes_the_legacy_file(svc, tmp_path, monkeypatch):
    payload = b"MODEL" * 1000
    good = hashlib.sha256(payload).hexdigest()
    models = tmp_path / "models"
    models.mkdir()
    (models / "A.xcfa").write_bytes(b"old")

    class Resp:
        def __init__(self, status=200, body=b"", text=""):
            self.status_code, self._body, self.text = status, body, text
            self.headers = {"content-length": str(len(body))}
        def raise_for_status(self): pass
        async def aiter_bytes(self, n):
            yield self._body
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

    class Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url): return Resp(text=SHA[0])
        def stream(self, method, url, headers=None): return Resp(body=payload)

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    SHA = [good]

    async def go(name):
        await svc.start_download(name, "http://x/m", "http://x/m.sha256")
        for _ in range(100):
            await asyncio.sleep(0.05)
            if svc.download_status(name)["done"]:
                break
        return svc.download_status(name)
    ok = run(go("A"))
    assert ok["done"] and ok["ok"] and ok["percent"] == 100
    assert (models / "A.fxa").read_bytes() == payload and not (models / "A.xcfa").exists()
    SHA[0] = "0" * 64
    bad = run(go("B"))
    assert bad["done"] and not bad["ok"] and "hash mismatch" in bad["error"]
    assert not (models / "B.fxa").exists()


def test_the_routes_and_the_cors_are_in_main():
    text = (Path(__file__).parent / "app" / "main.py").read_text(encoding="utf-8")        # main.py needs fastapi: read as text
    for route in ('"/api/visual/config"', '"/api/visual/render"', '"/api/visual/clip/{name}"', '"/api/visual/rest.png"', '"/api/visual/model_download"'):
        assert route in text
    assert "is_cross_origin_browser_request(origin, PORT)" in text and 'Access-Control-Allow-Origin": origin' in text
