from pathlib import Path

import pytest

import repair_tools.flatten_media_dir as fmd


@pytest.fixture
def directory(tmp_path: Path):
    d = tmp_path / "coll"
    (d / "Audio").mkdir(parents=True)
    (d / "Audio" / "a.wav").write_bytes(b"aaaa")
    (d / "Audio" / "dup.wav").write_bytes(b"bigger")
    (d / "dup.wav").write_bytes(b"x")
    return d


def run_main(monkeypatch, tmp_path, *argv):
    monkeypatch.setattr("sys.argv", ["flatten_media_dir", "--log-dir", str(tmp_path / "logs"), *argv])
    return fmd.main()


def test_flattens_and_keeps_larger_duplicate(directory, monkeypatch, tmp_path):
    assert run_main(monkeypatch, tmp_path, "--directory", str(directory)) == 0

    assert (directory / "a.wav").read_bytes() == b"aaaa"
    assert (directory / "dup.wav").read_bytes() == b"bigger"
    assert not (directory / "Audio").exists()


def test_dry_run_changes_nothing(directory, monkeypatch, tmp_path):
    before = {p: p.read_bytes() for p in directory.rglob("*") if p.is_file()}

    assert run_main(monkeypatch, tmp_path, "--directory", str(directory), "--dry-run") == 0

    assert {p: p.read_bytes() for p in directory.rglob("*") if p.is_file()} == before


def test_move_failure_exits_nonzero(directory, monkeypatch, tmp_path):
    def failing_move(*args, **kwargs):
        raise OSError("denied")

    monkeypatch.setattr(fmd.shutil, "move", failing_move)

    assert run_main(monkeypatch, tmp_path, "--directory", str(directory)) == 1
