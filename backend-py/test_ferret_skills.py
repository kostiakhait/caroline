import zipfile
from pathlib import Path

import pytest

from app import ferret_skills, skills


def _zip(path: Path, names: list[str]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name in names:
            z.writestr(f"ferret-skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: d {name}\n---\nbody\n")
    return path


def test_install_replaces_and_catalog_lists_only_the_router(tmp_path):
    ws = str(tmp_path / "ws")
    assert ferret_skills.install_zip(ws, _zip(tmp_path / "a.zip", ["ferret", "ferret-old"])) == 2
    assert ferret_skills.install_zip(ws, _zip(tmp_path / "b.zip", ["ferret", "ferret-new"])) == 2
    assert skills.find(ws, "ferret-old") is None and skills.find(ws, "ferret-new") is not None
    clause = skills.catalog_clause(ws)
    assert "- ferret: d ferret" in clause and "ferret-new" not in clause
    assert [p.name for p in (tmp_path / "ws" / "Skills").iterdir()] == [ferret_skills.FOLDER]


def test_a_broken_archive_keeps_the_old_library(tmp_path):
    ws = str(tmp_path / "ws")
    ferret_skills.install_zip(ws, _zip(tmp_path / "a.zip", ["ferret"]))
    with pytest.raises(ValueError):
        ferret_skills.install_zip(ws, _zip(tmp_path / "b.zip", ["other"]))
    assert skills.find(ws, "ferret") is not None
