"""rocat_code_open: a folder or a file of the person's micro IDE (chrome://code) is shown in the tab of the project that
holds it, else a new tab opens; rocat_tab_read gives what the IDE has open. A fake DevTools port stands in for RoCat."""

from __future__ import annotations

import asyncio
import json
import urllib.parse
from pathlib import Path

import pytest
from aiohttp import web

from app.plugins import rocat_tabs_plugin as plugin


class FakeRoCat:
    def __init__(self) -> None:
        self.tabs: list[dict] = []
        self.opened: list[str] = []
        self.activated: list[str] = []
        self.evaluated: list[str] = []
        self.port = 0

    def add(self, tab_id: str, url: str) -> None:
        self.tabs.append({"id": tab_id, "type": "page", "url": url, "title": "",
                          "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/ws/{tab_id}"})

    async def list(self, _r: web.Request) -> web.Response:
        return web.json_response(self.tabs)

    async def new(self, r: web.Request) -> web.Response:
        # the DevTools port cuts the address at a bare '&': it must come fully escaped
        assert "&" not in r.query_string, r.query_string
        url = urllib.parse.unquote(r.query_string)
        self.opened.append(url)
        self.add(f"new{len(self.opened)}", url)
        return web.json_response({"id": f"new{len(self.opened)}"})

    async def activate(self, r: web.Request) -> web.Response:
        self.activated.append(r.match_info["id"])
        return web.Response(text="ok")

    async def ws(self, r: web.Request) -> web.WebSocketResponse:
        sock = web.WebSocketResponse()
        await sock.prepare(r)
        async for msg in sock:
            data = json.loads(msg.data)
            expression = data["params"]["expression"]
            self.evaluated.append(expression)
            value = {"project": "X", "file": "Y"} if expression.startswith("window.rocatCode.state") else True
            await sock.send_json({"id": data["id"], "result": {"result": {"value": value}}})
        return sock


@pytest.fixture
def rocat(monkeypatch: pytest.MonkeyPatch):
    fake = FakeRoCat()
    app = web.Application()
    app.router.add_get("/json/list", fake.list)
    app.router.add_put("/json/new", fake.new)
    app.router.add_get("/json/activate/{id}", fake.activate)
    app.router.add_get("/ws/{id}", fake.ws)
    loop = asyncio.new_event_loop()
    runner = web.AppRunner(app)
    loop.run_until_complete(runner.setup())
    site = web.TCPSite(runner, "127.0.0.1", 0)
    loop.run_until_complete(site.start())
    fake.port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
    monkeypatch.setattr(plugin.rocat, "active", lambda: True)
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_PORT", str(fake.port))
    monkeypatch.setenv("CAROLINE_ROCAT_CDP_TOKEN", "t")
    yield fake, loop
    loop.run_until_complete(runner.cleanup())
    loop.close()


def _code(project: Path, file: Path | None = None) -> str:
    q = {"dir": str(project), **({"file": str(file)} if file else {})}
    return "chrome://code/?" + urllib.parse.urlencode(q)


def test_a_file_of_an_open_project_is_shown_in_its_tab(rocat, tmp_path: Path) -> None:
    fake, loop = rocat
    (tmp_path / "src").mkdir()
    f = tmp_path / "src" / "a.py"
    f.write_text("x = 1\n")
    fake.add("other", "https://example.com/")
    fake.add("ide", _code(tmp_path))
    out = json.loads(loop.run_until_complete(plugin.rocat_code_open({"path": str(f), "line": 3}, None))["text"])
    assert out["shown"]["id"] == "ide"
    assert fake.activated == ["ide"] and fake.opened == []
    assert fake.evaluated == [f"window.rocatCode.open({json.dumps(str(f))}, 3)"]


def test_the_deepest_project_holding_the_file_is_taken(rocat, tmp_path: Path) -> None:
    fake, loop = rocat
    inner = tmp_path / "inner"
    inner.mkdir()
    f = inner / "b.txt"
    f.write_text("")
    fake.add("outer", _code(tmp_path))
    fake.add("inner", _code(inner))
    loop.run_until_complete(plugin.rocat_code_open({"path": str(f)}, None))
    assert fake.activated == ["inner"]


def test_a_file_of_no_open_project_opens_a_new_tab_around_its_folder(rocat, tmp_path: Path) -> None:
    fake, loop = rocat
    f = tmp_path / "c.md"
    f.write_text("")
    loop.run_until_complete(plugin.rocat_code_open({"path": str(f), "line": 7}, None))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(fake.opened[0]).query)
    assert fake.opened[0].startswith("chrome://code/?")
    assert query == {"dir": [str(tmp_path)], "file": [str(f)], "line": ["7"]}


def test_a_folder_that_is_open_is_switched_to_not_opened_again(rocat, tmp_path: Path) -> None:
    fake, loop = rocat
    fake.add("ide", _code(tmp_path))
    loop.run_until_complete(plugin.rocat_code_open({"path": str(tmp_path)}, None))
    assert fake.activated == ["ide"] and fake.opened == [] and fake.evaluated == []


def test_a_missing_path_is_refused(rocat, tmp_path: Path) -> None:
    _fake, loop = rocat
    with pytest.raises(ValueError):
        loop.run_until_complete(plugin.rocat_code_open({"path": str(tmp_path / "nope")}, None))


def test_reading_the_ide_tab_gives_what_is_open() -> None:
    assert "window.rocatCode" in plugin._READ_JS and "code: code" in plugin._READ_JS  # noqa: SLF001


def test_an_address_with_several_query_parts_reaches_the_tab_whole(rocat) -> None:
    fake, loop = rocat
    url = "https://example.com/search?q=cats&page=2"
    loop.run_until_complete(plugin.rocat_tab_open({"url": url}, None))
    assert fake.opened == [url]


def _workspace(file: Path, folders: list[str], **extra) -> Path:
    file.write_text(json.dumps({"name": "W", "folders": [{"path": p} for p in folders], **extra}), encoding="utf-8")
    return file


def test_a_file_in_any_folder_of_an_open_workspace_is_shown_in_its_tab(rocat, tmp_path: Path) -> None:
    fake, loop = rocat
    a, b = tmp_path / "a", tmp_path / "elsewhere" / "b"
    a.mkdir()
    b.mkdir(parents=True)
    f = b / "x.go"
    f.write_text("")
    ws = _workspace(a / "p.rocat-workspace", [".", str(b)], caroline={"notes": "kept"})
    fake.add("ide", "chrome://code/?" + urllib.parse.urlencode({"ws": str(ws)}))
    out = json.loads(loop.run_until_complete(plugin.rocat_code_open({"path": str(f), "line": 2}, None))["text"])
    assert out["shown"]["id"] == "ide" and fake.opened == []
    assert fake.evaluated == [f"window.rocatCode.open({json.dumps(str(f))}, 2)"]


def test_a_workspace_file_opens_as_the_project(rocat, tmp_path: Path) -> None:
    fake, loop = rocat
    ws = _workspace(tmp_path / "p.rocat-workspace", ["."])
    loop.run_until_complete(plugin.rocat_code_open({"path": str(ws)}, None))
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(fake.opened[0]).query)
    assert query == {"ws": [str(ws)]}
    loop.run_until_complete(plugin.rocat_code_open({"path": str(ws)}, None))
    assert fake.activated == ["new1"] and len(fake.opened) == 1
