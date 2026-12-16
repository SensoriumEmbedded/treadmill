"""The private asset manifest: a declared file is read only while it is the
file the manifest pins, and every other case says why it cannot be had."""

import hashlib
import json
from pathlib import Path

import pytest

from treadmill.fixtures.assets import AssetError, Assets

IMAGE = bytes(range(256)) * 32


def _manifest(folder: Path, *entries: dict) -> Path:
    path = folder / "manifest.json"
    path.write_text(json.dumps({"files": list(entries)}), encoding="utf-8")
    return path


def _entry(name: str, path, data: bytes = IMAGE) -> dict:
    return {"name": name, "sha256": hashlib.sha256(data).hexdigest().upper(), "path": str(path)}


def test_a_declared_file_is_read_from_the_manifest_s_folder_or_an_absolute_path(tmp_path: Path):
    (tmp_path / "local.bin").write_bytes(IMAGE)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "far.bin").write_bytes(IMAGE)
    assets = Assets.load(_manifest(tmp_path, _entry("near.bin", "local.bin"),
                                   _entry("far.bin", elsewhere / "far.bin")))
    assert assets.read("near.bin") == IMAGE and assets.read("far.bin") == IMAGE
    assert assets.problems(("near.bin", "far.bin")) == []


def test_each_way_an_asset_cannot_be_had_says_why(tmp_path: Path):
    (tmp_path / "changed.bin").write_bytes(IMAGE[:-1] + b"\x00")
    assets = Assets.load(_manifest(tmp_path, _entry("gone.bin", "gone.bin"), _entry("changed.bin", "changed.bin")))
    problems = assets.problems(("gone.bin", "changed.bin", "never.bin"))
    assert len(problems) == 3
    assert "gone.bin" in problems[0] and "cannot be read" in problems[0]
    assert "not the file the manifest pins" in problems[1]
    assert "never.bin is not declared" in problems[2]
    with pytest.raises(AssetError, match="not the file the manifest pins"):
        assets.read("changed.bin")


def test_no_manifest_declares_nothing(tmp_path: Path):
    assets = Assets.load(tmp_path / "manifest.json")
    assert assets.problems(("a.bin",)) == [f"asset a.bin is not declared in {tmp_path / 'manifest.json'}"]


@pytest.mark.parametrize("text", ["{not json", '{"files": [{"name": "a.bin"}]}', '{"other": []}',
                                  '{"files": [{"name": "a.bin", "sha256": "00", "path": "a"},'
                                  ' {"name": "a.bin", "sha256": "00", "path": "b"}]}'],
                         ids=["not-json", "no-sha", "no-files", "twice"])
def test_a_manifest_that_cannot_be_read_is_one_reason_for_every_asset(tmp_path: Path, text: str):
    path = tmp_path / "manifest.json"
    path.write_text(text, encoding="utf-8")
    assets = Assets.load(path)
    problems = assets.problems(("a.bin", "b.bin"))
    assert len(problems) == 1 and problems[0].startswith(f"{path} cannot be read")
    with pytest.raises(AssetError, match="cannot be read"):
        assets.read("a.bin")
