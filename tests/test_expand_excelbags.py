import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

import repair_tools.expand_excelbags as eb


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


@pytest.fixture
def source(tmp_path: Path):
    base = tmp_path / "delivery"
    pm = base / "PreservationMasters"
    pm.mkdir(parents=True)
    (pm / "mym_123456_v01_pm.flac").write_bytes(b"audio one")
    pd.DataFrame(
        {"Classmark": ["123456"], "Title": ["A recording"], "Division Code": ["mym"]}
    ).to_excel(base / "sheet.xlsx", sheet_name="Preservation Master", index=False)
    return base


def run_main(monkeypatch, tmp_path, *argv):
    monkeypatch.setattr("sys.argv", ["expand_excelbags", "--logpath", str(tmp_path / "logs"), *argv])
    return eb.main()


def bag(source: Path) -> Path:
    return source / "expanded_bags" / "123456"


def test_expands_into_bag_with_verified_manifest(source, monkeypatch, tmp_path):
    (source / "manifest-md5.txt").write_text(f"{md5(b'audio one')}  data/PreservationMasters/mym_123456_v01_pm.flac\n")

    assert run_main(monkeypatch, tmp_path, "--package", str(source)) == 0

    copied = bag(source) / "data" / "PreservationMasters" / "mym_123456_v01_pm.flac"
    assert copied.read_bytes() == b"audio one"
    assert json.loads(copied.with_suffix(".json").read_text())["bibliographic"]["title"] == "A recording"
    manifest = (bag(source) / "manifest-md5.txt").read_text()
    assert f"{md5(b'audio one')}  data/PreservationMasters/mym_123456_v01_pm.flac" in manifest
    assert not list(bag(source).rglob(".*"))


def test_truncated_copy_from_earlier_run_is_caught(source, monkeypatch, tmp_path):
    (source / "manifest-md5.txt").write_text(f"{md5(b'audio one')}  data/PreservationMasters/mym_123456_v01_pm.flac\n")
    partial = bag(source) / "data" / "PreservationMasters" / "mym_123456_v01_pm.flac"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"audio")  # cut short

    assert run_main(monkeypatch, tmp_path, "--package", str(source)) == 1
    assert not (bag(source) / "manifest-md5.txt").exists()


def test_failed_copy_leaves_no_file(source, monkeypatch, tmp_path):
    def failing_copy(src, dst):
        Path(dst).write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(eb.shutil, "copy2", failing_copy)

    assert run_main(monkeypatch, tmp_path, "--package", str(source)) == 1
    assert not list((bag(source) / "data").rglob("*.flac"))
    assert not list(bag(source).rglob(".*partial"))


def test_rerun_does_not_index_its_own_output(source, monkeypatch, tmp_path):
    run_main(monkeypatch, tmp_path, "--package", str(source))
    index = eb.build_file_index(source)

    assert all("expanded_bags" not in str(p) for paths in index.values() for p in paths)


def test_no_package_is_usage_error(monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, tmp_path)
    assert exc.value.code == 2
