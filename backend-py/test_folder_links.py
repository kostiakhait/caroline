"""A link to a folder opens (PLAN-AKINAKES-AGENTS section 1в, 2026-12-28): any slash form, folder or file.
Run: python -m pytest test_folder_links.py -q"""

from urllib.parse import quote

import pytest

from app import file_download


@pytest.fixture
def tree(tmp_path):
    d = tmp_path / "p51hd" / "from aws" / "t8"
    d.mkdir(parents=True)
    (d / "a.txt").write_text("x")
    return tmp_path, d


def forms(d):
    s = str(d)
    fwd, back = s.replace("\\", "/"), s.replace("/", "\\")
    return [
        s, fwd, back, fwd + "/", back + "\\",
        quote(fwd, safe=""), quote(quote(fwd, safe=""), safe=""),
        "file:///" + fwd, "file://" + fwd if fwd.startswith("/") else "file:///" + fwd,
        "file:///" + quote(fwd, safe="/:"),
        "<" + fwd + ">", "/" + fwd if len(fwd) > 1 and fwd[1] == ":" else fwd,
    ]


def test_every_slash_form_finds_the_folder(tree):
    ws, d = tree
    for raw in forms(d):
        assert file_download.resolve_path(raw, str(ws), allow_dir=True) == d or \
            str(file_download.resolve_path(raw, str(ws), allow_dir=True)).rstrip("/\\") == str(d), raw


def test_a_folder_is_not_a_file_unless_asked(tree):
    ws, d = tree
    assert file_download.resolve_path(str(d), str(ws)) is None
    assert file_download.resolve_path(str(d / "a.txt"), str(ws)) == d / "a.txt"


def test_a_file_in_mixed_slashes(tree):
    ws, d = tree
    mixed = str(d).replace("\\", "/") + "\\a.txt"
    assert file_download.resolve_path(mixed, str(ws)) == d / "a.txt" or file_download.resolve_path(mixed, str(ws)).name == "a.txt"


def test_a_missing_folder_is_none(tree):
    ws, d = tree
    assert file_download.resolve_path(str(d / "nope"), str(ws), allow_dir=True) is None


def test_the_listing_links_files_to_download_and_folders_to_list(tree):
    ws, d = tree
    (d / "sub").mkdir()
    html = file_download.list_folder_html(d, "")
    assert "a.txt" in html and "download=1" in html
    assert "sub/" in html
    sub_link = [part for part in html.split("<li>") if "sub/" in part][0]
    assert "download=1" not in sub_link


def test_the_endpoint_lists_a_folder_instead_of_404(tree):
    from fastapi.testclient import TestClient
    from app.main import app

    ws, d = tree
    r = TestClient(app, base_url="http://127.0.0.1").get("/api/local-file", params={"path": str(d).replace("\\", "/"), "download": 1})
    assert r.status_code == 200 and "a.txt" in r.text and r.headers["content-type"].startswith("text/html")
    assert TestClient(app, base_url="http://127.0.0.1").get("/api/local-file", params={"path": str(d / "nope")}).status_code == 404
