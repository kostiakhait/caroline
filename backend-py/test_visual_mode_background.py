"""The selected character's two Visual Mode models come in the background, only with twice their size free on disk
(app/visual_mode.py BackgroundDownloads), and arriving files never switch the feature on by themselves.
Run: python -m pytest test_visual_mode_background.py -q"""

import json

import pytest

from app import visual_mode as vm


@pytest.fixture
def ws(tmp_path, monkeypatch):
    models = tmp_path / "models"          # does not exist yet, as on a fresh install
    monkeypatch.setenv("CAROLINE_MODELS_DIR", str(models))
    monkeypatch.setattr(vm, "_builtin_names_for_profile", lambda _ws: ["CarolineA", "CarolineB"])
    vm.background_downloads.queue, vm.background_downloads.current = [], None
    vm.background_downloads.skip = set()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return str(workspace), models


def test_models_dir_is_the_env_folder_even_before_it_exists(ws):
    _, models = ws
    assert vm.models_dir() == str(models)


def test_only_the_selected_characters_two(ws):
    workspace, _ = ws
    assert vm.missing_builtin_models(workspace) == ["CarolineA", "CarolineB"]


def test_what_is_on_disk_is_skipped(ws):
    workspace, models = ws
    models.mkdir()
    (models / "CarolineA.fxa").write_bytes(b"x")
    assert vm.missing_builtin_models(workspace) == ["CarolineB"]


def test_a_legacy_xcfa_works_until_the_fxa_replaces_it(ws):
    workspace, models = ws
    models.mkdir()
    (models / "CarolineA.xcfa").write_bytes(b"x")
    assert vm.model_file("CarolineA") == models / "CarolineA.xcfa"
    assert "CarolineA" in vm.missing_builtin_models(workspace)        # still to be downloaded as .fxa
    assert not vm.drop_legacy_model("CarolineA")                      # no .fxa yet: the old file stays
    (models / "CarolineA.fxa").write_bytes(b"y")
    assert vm.model_file("CarolineA") == models / "CarolineA.fxa"
    assert vm.drop_legacy_model("CarolineA") and not (models / "CarolineA.xcfa").exists()


def test_one_at_a_time_each_finished_file_starts_the_next(ws):
    workspace, _ = ws
    bg = vm.BackgroundDownloads()
    assert bg.begin(workspace, set()) == "CarolineA"
    assert bg.done("CarolineA", True) == "CarolineB"
    assert bg.done("CarolineB", True) is None


def test_a_failure_stops_the_chain_until_the_next_start(ws):
    workspace, _ = ws
    bg = vm.BackgroundDownloads()
    bg.begin(workspace, set())
    assert bg.done("CarolineA", False) is None
    assert bg.queue == []
    assert bg.begin(workspace, set()) == "CarolineA"      # the next start tries again


def test_files_the_toggle_started_are_not_started_twice(ws):
    workspace, _ = ws
    bg = vm.BackgroundDownloads()
    assert bg.begin(workspace, {"CarolineA", "CarolineB"}) is None
    bg2 = vm.BackgroundDownloads()
    bg2.begin(workspace, set())
    bg2.taken_over("CarolineB")
    assert bg2.queue == []


def test_a_new_character_follows_the_download_under_way(ws, monkeypatch):
    workspace, _ = ws
    bg = vm.BackgroundDownloads()
    bg.begin(workspace, set())
    monkeypatch.setattr(vm, "_builtin_names_for_profile", lambda _ws: ["PeterA", "PeterB"])
    assert bg.retarget(workspace) is None
    assert bg.done("CarolineA", True) == "PeterA"
    idle = vm.BackgroundDownloads()
    assert idle.retarget(workspace) == "PeterA"


@pytest.mark.parametrize("free, partial, refused", [(240, 0, False), (239, 0, True), (234, 6, False), (233, 6, True)])
def test_models_may_take_a_tenth_of_the_room(ws, monkeypatch, free, partial, refused):
    _, models = ws
    models.mkdir()
    if partial:
        (models / "CarolineA.fxa.downloading").write_bytes(b"x" * partial)
    monkeypatch.setattr(vm, "_remote_size", lambda _url: 12)
    monkeypatch.setattr(vm, "_free_bytes", lambda: free)
    monkeypatch.delenv("CAROLINE_ROCAT_CONTROL", raising=False)
    problem = vm._space_problem([("CarolineA", "u1"), ("CarolineB", "u2")])
    assert (problem is not None) == refused


def test_an_unknown_size_downloads_nothing(ws, monkeypatch):
    def offline(_url):
        raise OSError("offline")
    monkeypatch.setattr(vm, "_remote_size", offline)
    assert vm._space_problem([("CarolineA", "u")])


def test_a_purchased_model_does_not_move_the_chain(ws):
    workspace, _ = ws
    bg = vm.BackgroundDownloads()
    bg.begin(workspace, set())
    assert bg.done("Alice", True) is None
    assert bg.current == "CarolineA"


def test_nothing_missing_nothing_started(ws):
    workspace, models = ws
    models.mkdir()
    for n in ("CarolineA", "CarolineB"):
        (models / f"{n}.fxa").write_bytes(b"x")
    assert vm.BackgroundDownloads().begin(workspace, set()) is None


def test_the_message_is_the_one_the_host_downloads_from():
    m = vm.builtin_download_message("PeterA")
    assert m["type"] == "visual_model_download_start" and m["modelName"] == "PeterA"
    assert m["url"].endswith("/models/PeterA.fxa") and m["shaUrl"].endswith("/PeterA.fxa.sha256")


def test_enabling_is_a_separate_wish_that_a_download_never_sets(ws):
    workspace, _ = ws
    assert not vm.is_enable_when_ready(workspace) and not vm.is_visual_mode_enabled(workspace)
    vm.set_enable_when_ready(workspace, True)
    assert vm.is_enable_when_ready(workspace) and not vm.is_visual_mode_enabled(workspace)
    vm.set_visual_mode_enabled(workspace, True)           # the toggle's own completion
    assert vm.is_visual_mode_enabled(workspace) and not vm.is_enable_when_ready(workspace)
    vm.set_enable_when_ready(workspace, True)
    vm.set_visual_mode_enabled(workspace, False)          # switching it off cancels the wish
    assert not vm.is_enable_when_ready(workspace)
    assert json.loads((vm._settings_path(workspace)).read_text())["enabled"] is False


def test_models_and_cache_share_one_tenth_of_the_room(tmp_path, monkeypatch):
    gb = 1_000_000_000
    monkeypatch.setattr(vm, "models_dir", lambda: str(tmp_path))
    monkeypatch.setattr(vm, "_remote_size", lambda url: 3 * gb)
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL", "")
    monkeypatch.setattr(vm, "_free_bytes", lambda: 100 * gb)
    # outside RoCat: 3 GB of 100 GB free is within a tenth
    assert vm._space_problem([("CarolineA", "u")]) is None
    monkeypatch.setattr(vm, "_remote_size", lambda url: 11 * gb)
    assert "a tenth" in vm._space_problem([("CarolineA", "u")])
    # RoCat knows the cache too: it says no although the models alone would fit
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL", "127.0.0.1:1")
    monkeypatch.setenv("CAROLINE_ROCAT_CONTROL_TOKEN", "t")
    monkeypatch.setattr(vm, "_remote_size", lambda url: 3 * gb)
    monkeypatch.setattr(vm, "_rocat_room", lambda need: {"ok": False, "free": 50 * gb, "models": 0, "cache": 4 * gb, "budget": 5 * gb})
    assert "5.0 GB" in vm._space_problem([("CarolineA", "u")])
    monkeypatch.setattr(vm, "_rocat_room", lambda need: {"ok": True, "free": 50 * gb, "models": 0, "cache": 1 * gb, "budget": 5 * gb})
    assert vm._space_problem([("CarolineA", "u")]) is None
