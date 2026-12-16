import shutil
import subprocess
from pathlib import Path

import pytest

import repair_tools.verify_transcode as vt

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def make_video(path: Path, seconds: float):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=64x48:rate=10:duration={seconds}",
         "-c:v", "ffv1", str(path)],
        check=True,
    )


@pytest.fixture
def package(tmp_path: Path):
    pkg = tmp_path / "123456"
    make_video(pkg / "data" / "PreservationMasters" / "mym_123456_v01_pm.mkv", 2)
    make_video(pkg / "data" / "ServiceCopies" / "mym_123456_v01_sc.mkv", 2)
    return pkg


def run_main(monkeypatch, tmp_path, *argv):
    monkeypatch.setattr("sys.argv", ["verify_transcode", "--logpath", str(tmp_path / "logs"), *argv])
    return vt.main()


def test_matching_pair_verifies_and_framemd5_leaves_no_sidecars(package, monkeypatch, tmp_path):
    assert run_main(monkeypatch, tmp_path, "--package", str(package), "--check-framemd5") == 0
    assert not list(package.rglob("*.framemd5"))


def test_duration_mismatch_is_invalid_and_deleted(package, monkeypatch, tmp_path):
    sc = package / "data" / "ServiceCopies" / "mym_123456_v01_sc.mkv"
    sc.unlink()
    make_video(sc, 5)

    assert run_main(monkeypatch, tmp_path, "--package", str(package), "--delete-invalid") == 1
    assert not sc.exists()


def test_probe_failure_never_deletes(package, monkeypatch, tmp_path):
    monkeypatch.setattr(vt, "get_media_duration", lambda path: -1.0)
    sc = package / "data" / "ServiceCopies" / "mym_123456_v01_sc.mkv"

    assert run_main(monkeypatch, tmp_path, "--package", str(package), "--delete-invalid") == 1
    assert sc.exists()


def test_missing_sc_exits_1(package, monkeypatch, tmp_path):
    (package / "data" / "ServiceCopies" / "mym_123456_v01_sc.mkv").unlink()
    (package / "data" / "ServiceCopies" / "other_v02_sc.mkv").write_bytes(b"x")

    assert run_main(monkeypatch, tmp_path, "--package", str(package)) == 1


def test_verify_transcode_success_stays_boolean(package, monkeypatch):
    pm = package / "data" / "PreservationMasters" / "mym_123456_v01_pm.mkv"
    sc = package / "data" / "ServiceCopies" / "mym_123456_v01_sc.mkv"
    assert vt.verify_transcode_success(pm, sc, 0.5) is True

    monkeypatch.setattr(vt, "get_media_duration", lambda path: -1.0)
    assert vt.verify_transcode_success(pm, sc, 0.5) is False
