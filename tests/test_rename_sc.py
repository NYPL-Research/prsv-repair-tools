import hashlib
from pathlib import Path

import pytest

import repair_tools.rename_sc as rs


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


@pytest.fixture
def package(tmp_path: Path):
    pkg = tmp_path / "123456"
    sc = pkg / "data" / "ServiceCopies"
    sc.mkdir(parents=True)
    (sc / "a_v01_em.mp4").write_bytes(b"one")
    (pkg / "manifest-md5.txt").write_text(f"{md5(b'one')}  data/ServiceCopies/a_v01_em.mp4\n")
    (pkg / "tagmanifest-md5.txt").write_text("0" * 32 + "  manifest-md5.txt\n")
    return pkg


def test_renames_and_updates_manifests(package):
    renamed, problems = rs.fix_service_copy_names(package)

    assert renamed == {"a_v01_em.mp4": "a_v01_sc.mp4"} and problems == 0
    assert (package / "data" / "ServiceCopies" / "a_v01_sc.mp4").exists()
    manifest = (package / "manifest-md5.txt").read_text()
    assert "a_v01_sc.mp4" in manifest and "_em.mp4" not in manifest
    tag_hash = (package / "tagmanifest-md5.txt").read_text().split()[0]
    assert tag_hash == md5((package / "manifest-md5.txt").read_bytes())


def test_identical_existing_sc_deletes_em_and_drops_it_from_manifest(package):
    sc = package / "data" / "ServiceCopies"
    (sc / "a_v01_sc.mp4").write_bytes(b"one")
    with open(package / "manifest-md5.txt", "a") as f:
        f.write(f"{md5(b'one')}  data/ServiceCopies/a_v01_sc.mp4\n")

    _, problems = rs.fix_service_copy_names(package)

    assert problems == 0
    assert not (sc / "a_v01_em.mp4").exists()
    assert (package / "manifest-md5.txt").read_text() == f"{md5(b'one')}  data/ServiceCopies/a_v01_sc.mp4\n"


def test_different_existing_sc_keeps_both(package):
    sc = package / "data" / "ServiceCopies"
    (sc / "a_v01_sc.mp4").write_bytes(b"two")

    _, problems = rs.fix_service_copy_names(package)

    assert problems == 1
    assert (sc / "a_v01_em.mp4").read_bytes() == b"one"
    assert (sc / "a_v01_sc.mp4").read_bytes() == b"two"


def test_dry_run_changes_nothing(package):
    before = {p: p.read_bytes() for p in package.rglob("*") if p.is_file()}

    rs.fix_service_copy_names(package, test_mode=True)

    assert {p: p.read_bytes() for p in package.rglob("*") if p.is_file()} == before
