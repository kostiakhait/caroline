"""Reviews of an Akinakes agent's work (app/agent_reviews.py; PLAN-AKINAKES-AGENTS 1ж): one decision a version, points as
data, a point done only with a changed file, a subject stopped after a point went back open twice in a row."""

from __future__ import annotations

import pytest

from app import agent_reviews as ar


@pytest.fixture()
def agent_dir(tmp_path):
    return tmp_path / "ak-1"


def _file(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content)
    return str(path)


def test_a_report_needs_a_version_files_that_exist_and_a_subject(agent_dir, tmp_path):
    with pytest.raises(ValueError):
        ar.submit(agent_dir, "plane", "", [_file(tmp_path, "a.png", b"1")])
    with pytest.raises(ValueError):
        ar.submit(agent_dir, "plane", "v1", [])
    with pytest.raises(ValueError):
        ar.submit(agent_dir, "plane", "v1", [str(tmp_path / "missing.png")])
    with pytest.raises(ValueError):
        ar.submit(agent_dir, " ", "v1", [_file(tmp_path, "b.png", b"1")])


def test_one_decision_a_version_and_later_findings_go_in_as_points(agent_dir, tmp_path):
    side = _file(tmp_path, "side.png", b"v1")
    ar.submit(agent_dir, "Plane", "v1", [side])
    result = ar.verdict(agent_dir, "plane", "v1", "return", new_items=["canopy frames too thick", "prop flat"])
    assert [i["id"] for i in result["open"]] == ["p1", "p2"]
    with pytest.raises(ValueError, match="already returned"):
        ar.verdict(agent_dir, "plane", "v1", "return", new_items=["another list"])
    added = ar.add_items(agent_dir, "plane", ["wheels faceted"])
    assert added[0]["id"] == "p3" and added[0]["openedIn"] == "v1"


def test_a_point_is_done_only_with_a_file_that_changed(agent_dir, tmp_path):
    side = _file(tmp_path, "side.png", b"v1")
    ar.submit(agent_dir, "plane", "v1", [side])
    ar.verdict(agent_dir, "plane", "v1", "return", new_items=["canopy"])
    got = ar.submit(agent_dir, "plane", "v2", [side], done={"p1": [side]})       # the same picture: refused
    assert "p1" in got["refused"] and not got["review"]["claims"]
    _file(tmp_path, "side.png", b"v2")
    got = ar.submit(agent_dir, "plane", "v3", [side], done={"p1": [side]})       # changed: taken
    assert got["review"]["claims"] == {"p1": [side.replace("\\", "/")]} and not got["refused"]
    result = ar.verdict(agent_dir, "plane", "v3", "accept")
    assert result["open"] == [] and ar.load(agent_dir)["subjects"]["plane"]["accepted"] == "v3"


def test_the_same_version_handed_in_again_is_merged_not_sent_twice(agent_dir, tmp_path):
    a = _file(tmp_path, "a.png", b"1")
    assert ar.submit(agent_dir, "plane", "v1", [a])["merged"] is False
    assert ar.submit(agent_dir, "plane", "v1", [a])["merged"] is True
    assert len(ar.load(agent_dir)["subjects"]["plane"]["versions"]) == 1


def test_only_the_latest_version_is_decided(agent_dir, tmp_path):
    a = _file(tmp_path, "a.png", b"1")
    ar.submit(agent_dir, "plane", "v1", [a])
    _file(tmp_path, "a.png", b"2")
    ar.submit(agent_dir, "plane", "v2", [a])
    with pytest.raises(ValueError, match="not the latest"):
        ar.verdict(agent_dir, "plane", "v1", "accept")
    assert ar.load(agent_dir)["subjects"]["plane"]["versions"][0]["status"] == "superseded"


def test_an_acceptance_is_taken_back_only_with_the_file_that_shows_why(agent_dir, tmp_path):
    a = _file(tmp_path, "pair_ph01.png", b"1")
    ar.submit(agent_dir, "plane", "v1", [a])
    ar.verdict(agent_dir, "plane", "v1", "accept")
    with pytest.raises(ValueError, match="already accepted"):
        ar.verdict(agent_dir, "plane", "v1", "return", new_items=["prop"], reopen_reason="I looked again")
    result = ar.verdict(agent_dir, "plane", "v1", "return", new_items=["prop flat"], reopen_reason="pair_ph01.png: the prop is a plate")
    assert result["decision"] == "return" and ar.load(agent_dir)["subjects"]["plane"]["accepted"] is None


def test_a_point_returned_open_twice_in_a_row_stops_the_subject(agent_dir, tmp_path):
    a = _file(tmp_path, "a.png", b"1")
    ar.submit(agent_dir, "plane", "v1", [a])
    assert ar.verdict(agent_dir, "plane", "v1", "return", new_items=["photorealism"])["stalled"] is None
    for n, version in enumerate(("v2", "v3"), start=2):
        _file(tmp_path, "a.png", str(n).encode())
        ar.submit(agent_dir, "plane", version, [a], done={"p1": [a]})
        result = ar.verdict(agent_dir, "plane", version, "return", reopen={"p1": "still a CG model"})
    assert result["stalled"] == ["p1"]
    _file(tmp_path, "a.png", b"4")
    with pytest.raises(ValueError, match="STOPPED"):
        ar.submit(agent_dir, "plane", "v4", [a])
    assert "STOPPED" in ar.prompt_text(agent_dir)
    ar.unstall(agent_dir, "plane", "rebuild on the shared aircraft modules")
    assert ar.submit(agent_dir, "plane", "v4", [a])["review"]["status"] == "pending"
    assert "rebuild on the shared aircraft modules" in ar.prompt_text(agent_dir)


def test_a_point_that_moves_does_not_stop_anything(agent_dir, tmp_path):
    a = _file(tmp_path, "a.png", b"1")
    ar.submit(agent_dir, "plane", "v1", [a])
    ar.verdict(agent_dir, "plane", "v1", "return", new_items=["canopy", "prop"])
    _file(tmp_path, "a.png", b"2")
    ar.submit(agent_dir, "plane", "v2", [a], done={"p1": [a], "p2": [a]})
    result = ar.verdict(agent_dir, "plane", "v2", "return", reopen={"p2": "blades still flat"})
    assert result["stalled"] is None                                       # p2 reopened once
    _file(tmp_path, "a.png", b"3")
    ar.submit(agent_dir, "plane", "v3", [a], done={"p2": [a]})
    result = ar.verdict(agent_dir, "plane", "v3", "accept")
    assert result["stalled"] is None and result["open"] == []


def test_review_rung_is_the_model_of_the_latest_unaccepted_version(agent_dir, tmp_path):
    a = _file(tmp_path, "a.png", b"1")
    assert ar.review_rung(agent_dir) is None
    ar.submit(agent_dir, "plane", "v1", [a], rung="opus")
    assert ar.review_rung(agent_dir) == "opus"
    ar.verdict(agent_dir, "plane", "v1", "accept")
    assert ar.review_rung(agent_dir) is None


def test_dropped_points_leave_the_work_list(agent_dir, tmp_path):
    a = _file(tmp_path, "a.png", b"1")
    ar.submit(agent_dir, "plane", "v1", [a])
    ar.verdict(agent_dir, "plane", "v1", "return", new_items=["wrong finding", "real one"])
    ar.drop_item(agent_dir, "plane", "p1", "the photo shows the same")
    text = ar.prompt_text(agent_dir)
    assert "real one" in text and "wrong finding" not in text
