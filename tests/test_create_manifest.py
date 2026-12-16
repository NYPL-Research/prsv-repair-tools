import hashlib
from pathlib import Path

import pytest

import repair_tools.create_manifest as cm


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


@pytest.fixture
def bag(tmp_path: Path):
    bag = tmp_path / "123456"
    (bag / "data" / "PreservationMasters").mkdir(parents=True)
    (bag / "data" / "PreservationMasters" / "a.flac").write_bytes(b"aaa")
    (bag / "data" / "PreservationMasters" / "b.flac").write_bytes(b"bbb")
    return bag


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["create_manifest", *argv])
    return cm.main()


def test_adds_missing_files_keeping_existing_entries(bag, monkeypatch):
    # existing last line has no trailing newline
    (bag / "manifest-md5.txt").write_text(f"{md5(b'aaa')}  data/PreservationMasters/a.flac")

    assert run_main(monkeypatch, "--bagpath", str(bag), "--md5") == 0

    assert (bag / "manifest-md5.txt").read_text() == (
        f"{md5(b'aaa')}  data/PreservationMasters/a.flac\n"
        f"{md5(b'bbb')}  data/PreservationMasters/b.flac\n"
    )
    assert not list(bag.glob(".*.tmp"))


def test_unreadable_manifest_is_not_overwritten(bag, monkeypatch):
    manifest = bag / "manifest-md5.txt"
    manifest.write_bytes(b"\xff\xfe not utf-8 \xff")
    before = manifest.read_bytes()

    assert run_main(monkeypatch, "--bagpath", str(bag), "--md5") == 1
    assert manifest.read_bytes() == before


def test_failed_write_keeps_old_manifest(bag, monkeypatch):
    manifest = bag / "manifest-md5.txt"
    manifest.write_text(f"{md5(b'aaa')}  data/PreservationMasters/a.flac\n")

    def failing_replace(*args):
        raise OSError("disk full")

    monkeypatch.setattr(cm.os, "replace", failing_replace)

    assert run_main(monkeypatch, "--bagpath", str(bag), "--md5") == 1
    assert manifest.read_text() == f"{md5(b'aaa')}  data/PreservationMasters/a.flac\n"
    assert not list(bag.glob(".*.tmp"))


def test_verify_reports_corruption(bag, monkeypatch):
    (bag / "manifest-md5.txt").write_text(
        f"{md5(b'aaa')}  data/PreservationMasters/a.flac\n"
        f"{md5(b'xxx')}  data/PreservationMasters/b.flac\n"
    )

    assert run_main(monkeypatch, "--bagpath", str(bag), "--verify") == 1
