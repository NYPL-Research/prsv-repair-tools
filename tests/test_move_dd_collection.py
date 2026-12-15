import json
import shutil
from pathlib import Path

import pytest

import repair_tools.move_dd_collection as mdc

pytestmark = pytest.mark.skipif(shutil.which("rsync") is None, reason="needs rsync")


def make_bag(source: Path, name: str, collection="M1234"):
    pm = source / name / "data" / "PreservationMasters"
    pm.mkdir(parents=True)
    (pm / "a_pm.json").write_text(json.dumps({"bibliographic": {"cmsCollectionID": collection}}))
    (pm / "a_pm.iso").write_bytes(b"disc")
    return source / name


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["move_dd_collection", *argv])
    return mdc.main()


def test_moves_bag_into_collection_folder(tmp_path, monkeypatch):
    source, dest = tmp_path / "src", tmp_path / "dest"
    dest.mkdir()
    make_bag(source, "111111")

    assert run_main(monkeypatch, "--source", str(source), "--movedir", str(dest)) == 0

    assert (dest / "M1234" / "111111" / "data" / "PreservationMasters" / "a_pm.iso").read_bytes() == b"disc"
    assert not source.exists()  # emptied source folder removed


def test_existing_destination_bag_is_left_alone(tmp_path, monkeypatch):
    source, dest = tmp_path / "src", tmp_path / "dest"
    make_bag(source, "111111")
    (dest / "M1234" / "111111").mkdir(parents=True)

    assert run_main(monkeypatch, "--source", str(source), "--movedir", str(dest)) == 1

    assert (source / "111111" / "data" / "PreservationMasters" / "a_pm.iso").exists()


def test_unsafe_collection_id_is_rejected(tmp_path, monkeypatch):
    source, dest = tmp_path / "src", tmp_path / "dest"
    dest.mkdir()
    make_bag(source, "111111", collection="../escape")

    assert run_main(monkeypatch, "--source", str(source), "--movedir", str(dest)) == 1
    assert not (tmp_path / "escape").exists()


def test_files_left_in_source_are_kept(tmp_path, monkeypatch):
    bag = make_bag(tmp_path / "src", "111111")
    late = bag / "late.txt"

    def fake_rsync(cmd, **kwargs):
        late.write_text("arrived during copy")
        (Path(cmd[-1]) / bag.name).mkdir(parents=True)
        for f in bag.rglob("*_pm.*"):
            f.unlink()

        class Result:
            returncode = 0
            stderr = ""
        return Result()

    monkeypatch.setattr(mdc.subprocess, "run", fake_rsync)
    assert not mdc.move_bag(bag, tmp_path / "dest" / "M1234")
    assert late.exists()


def test_missing_movedir_is_usage_error(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, "--source", str(tmp_path), "--movedir", str(tmp_path / "nope"))
    assert exc.value.code == 2
