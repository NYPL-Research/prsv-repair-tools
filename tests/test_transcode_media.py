import hashlib
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import repair_tools.transcode_media as tm

pytestmark = pytest.mark.skipif(
    shutil.which("flac") is None or shutil.which("ffmpeg") is None, reason="needs flac and ffmpeg"
)


@pytest.fixture
def package(tmp_path: Path):
    pkg = tmp_path / "123456"
    pm = pkg / "data" / "PreservationMasters"
    pm.mkdir(parents=True)
    wav = pm / "mym_123456_v01_pm.wav"
    tone = (np.sin(np.linspace(0, 300, 48000)) * 0.1).astype(np.float32)
    sf.write(str(wav), tone, 48000, subtype="PCM_24")
    digest = hashlib.md5(wav.read_bytes()).hexdigest()
    (pkg / "manifest-md5.txt").write_text(f"{digest}  data/PreservationMasters/{wav.name}\n")
    return pkg


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["transcode_media", *argv])
    return tm.main()


def pm_folder(pkg: Path) -> Path:
    return pkg / "data" / "PreservationMasters"


def test_wav_becomes_verified_flac_and_source_is_removed(package, monkeypatch):
    assert run_main(monkeypatch, "--package", str(package), "--type", "wav") == 0

    flac = pm_folder(package) / "mym_123456_v01_pm.flac"
    assert sf.info(str(flac)).frames == 48000
    assert not (pm_folder(package) / "mym_123456_v01_pm.wav").exists()
    assert not list(package.rglob("*.partial*"))
    assert not list(package.rglob("*.framemd5"))


def test_checksum_mismatch_keeps_source_and_exits_1(package, monkeypatch):
    (package / "manifest-md5.txt").write_text("0" * 32 + "  data/PreservationMasters/mym_123456_v01_pm.wav\n")

    assert run_main(monkeypatch, "--package", str(package), "--type", "wav") == 1
    assert (pm_folder(package) / "mym_123456_v01_pm.wav").exists()
    assert not (pm_folder(package) / "mym_123456_v01_pm.flac").exists()


def test_failed_lossless_check_leaves_no_output(package, monkeypatch):
    monkeypatch.setattr(tm, "verify_lossless", lambda src, dst: False)

    assert run_main(monkeypatch, "--package", str(package), "--type", "wav") == 1
    assert (pm_folder(package) / "mym_123456_v01_pm.wav").exists()
    assert not list(pm_folder(package).glob("*.flac"))
    assert not list(package.rglob("*.partial*"))


def test_interrupted_transcode_leaves_no_partial(package, monkeypatch):
    real_run = subprocess.run

    def interrupted(cmd, *args, **kwargs):
        if cmd[0] == "flac":
            real_run(cmd, *args, **kwargs)
            tm.exit_on_sigterm(15, None)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(tm.subprocess, "run", interrupted)
    with pytest.raises(SystemExit):
        run_main(monkeypatch, "--package", str(package), "--type", "wav")

    assert (pm_folder(package) / "mym_123456_v01_pm.wav").exists()
    assert not list(pm_folder(package).glob("*.flac"))
    assert not list(package.rglob("*.partial*"))


def test_lossless_check_catches_different_audio(package, tmp_path):
    wav = pm_folder(package) / "mym_123456_v01_pm.wav"
    other = tmp_path / "other.flac"
    data, sr = sf.read(str(wav), dtype="int32")
    data[100] += 256  # one changed sample
    sf.write(str(other), data, sr, subtype="PCM_24")

    assert not tm.verify_lossless(wav, other)


def test_mov_with_audio_becomes_verified_mkv(tmp_path, monkeypatch):
    pm = tmp_path / "123456" / "data" / "PreservationMasters"
    pm.mkdir(parents=True)
    mov = pm / "mym_123456_v01_pm.mov"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error",
         "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2:sample_rate=48000",
         "-c:v", "v210", "-c:a", "pcm_s24le", str(mov)],
        check=True,
    )

    assert run_main(monkeypatch, "--package", str(tmp_path / "123456"), "--type", "mov") == 0
    assert (pm / "mym_123456_v01_pm.mkv").exists()
    assert not mov.exists()
