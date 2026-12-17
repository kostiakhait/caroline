"""The filler clip packs (app/filler_packs.py): fetched for the models on disk, verified, unpacked into the host's cache.
Run: python -m pytest test_filler_packs.py -q"""

import asyncio
import hashlib
import io
import tarfile

import pytest

from app import filler_packs as fp

CLIP, REST = "a" * 40 + ".webm", "rest-" + "b" * 40 + ".png"


def _tar(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def server(tmp_path, monkeypatch):
    models = tmp_path / "models"
    models.mkdir()
    (models / "CarolineA.fxa").write_bytes(b"model")
    cache = tmp_path / "cache"
    monkeypatch.setenv("CAROLINE_MODELS_DIR", str(models))
    monkeypatch.setenv("XCFA_CLIP_CACHE", str(cache))
    pack = _tar({CLIP: b"clip", REST: b"rest", "../evil.webm": b"no", "notes.txt": b"no"})
    state = {"pack": pack, "sha": hashlib.sha256(pack).hexdigest(), "asked": []}

    def fetch(url):
        state["asked"].append(url.rsplit("/", 1)[1])
        return state["sha"].encode() if url.endswith(".sha256") else state["pack"]

    monkeypatch.setattr(fp, "_fetch", fetch)
    return state, cache, tmp_path


def run(platform="linux-x86_64"):
    asyncio.run(fp.ensure_filler_packs(platform))


def test_only_the_models_on_disk_and_only_cache_names_are_unpacked(server):
    state, cache, root = server
    run()
    assert state["asked"] == ["CarolineA-clips.tar.sha256", "CarolineA-clips.tar"]
    assert (cache / CLIP).read_bytes() == b"clip" and (cache / REST).read_bytes() == b"rest"
    assert not (root / "evil.webm").exists() and not (cache / "notes.txt").exists()


def test_installed_is_not_fetched_again_until_the_system_cleans_a_clip(server):
    state, cache, _ = server
    run()
    state["asked"].clear()
    run()
    assert state["asked"] == []
    (cache / CLIP).unlink()
    run()
    assert (cache / CLIP).exists()


def test_a_wrong_hash_installs_nothing(server):
    state, cache, _ = server
    state["sha"] = "0" * 64
    run()
    assert not cache.exists()


def test_macos_has_a_pack_of_its_own_and_beroun_none(server):
    state, _, _ = server
    run("macos-arm64")
    assert state["asked"][-1] == "CarolineA-clips-mac.tar"
    state["asked"].clear()
    run("beroun")
    assert state["asked"] == []


def test_windows_reads_its_own_folder():
    assert fp.clip_cache_dir("windows").name == "CarolineVisualModeClips"
