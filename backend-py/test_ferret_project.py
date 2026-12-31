import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import ferret_project as fp


def serve(answer, seen):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("X-RoCat-Token")))
            body = json.dumps(answer).encode()
            self.send_response(200 if answer else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_the_project_of_a_tab_and_of_its_background_sessions():
    assert fp.project_id("p-knight") == "knight"
    assert fp.project_id(fp.pseudo_tab.pseudo_tab_id("p-knight", "sa-1")) == "knight"
    assert fp.project_id("1") is None


def test_the_folder_is_asked_of_rocat(monkeypatch, tmp_path):
    seen = []
    server = serve({"dir": str(tmp_path)}, seen)
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL", f"127.0.0.1:{server.server_port}")
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL_TOKEN", "t0k")
    assert fp.project_dir("p-knight") == str(tmp_path)
    assert seen == [("/ferret/projects/knight/dir", "t0k")]
    server.shutdown()


def test_without_rocat_or_without_the_route_there_is_no_folder(monkeypatch):
    monkeypatch.delenv("CAROLINE_ROCAT_CONTROL", raising=False)
    assert fp.project_dir("p-knight") is None
    server = serve(None, [])
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL", f"127.0.0.1:{server.server_port}")
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL_TOKEN", "t")
    assert fp.project_dir("p-knight") is None
    server.shutdown()


def test_the_clause_names_the_folders(monkeypatch, tmp_path):
    release = tmp_path / "rel"
    (release / "tools" / "ferret").mkdir(parents=True)
    (release / "tools" / "ferret" / "ferret.mjs").write_text("")
    monkeypatch.setenv("CAROLINE_FERRET_RELEASE_DIR", str(release))
    text = fp.clause(str(tmp_path / "proj"))
    assert str(tmp_path / "proj") in text and "sources/" in text and "ferret.mjs" in text
    assert "aircraft" not in text                       # a release without the aircraft scripts: the command is not offered
    (release / "tools" / "aircraft").mkdir()
    assert "ferret-aircraft" in fp.clause(str(tmp_path / "proj"))
