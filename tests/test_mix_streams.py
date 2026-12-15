import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import repair_tools.mix_streams as ms

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture
def package(tmp_path: Path):
    pm = tmp_path / "123456" / "data" / "PreservationMasters"
    pm.mkdir(parents=True)
    tone = (np.sin(np.linspace(0, 200, 48000)) * 0.1).astype(np.float32)
    for n in (1, 2):
        sf.write(str(pm / f"mym_123456_v01s0{n}_pm.flac"), tone, 48000, subtype="PCM_24")
    return tmp_path


def run_main(monkeypatch, tmp_path, *argv):
    monkeypatch.setattr("sys.argv", ["mix_streams", "--log_path", str(tmp_path / "mix.log"), *argv])
    return ms.main()


def test_mixes_streams_into_one_file(package, monkeypatch, tmp_path):
    assert run_main(monkeypatch, tmp_path, "--directory", str(package)) == 0

    pm = package / "123456" / "data" / "PreservationMasters"
    assert sf.info(str(pm / "mym_123456_v01_pm.flac")).frames == 48000
    assert list(pm.glob(".*partial*")) == []


def test_ffmpeg_failure_leaves_no_output_and_exits_1(package, monkeypatch, tmp_path):
    real_run = subprocess.run

    def failing_ffmpeg(cmd, *args, **kwargs):
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"half a file")
            raise subprocess.CalledProcessError(1, cmd, stderr=b"boom")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(ms.subprocess, "run", failing_ffmpeg)

    assert run_main(monkeypatch, tmp_path, "--directory", str(package)) == 1
    pm = package / "123456" / "data" / "PreservationMasters"
    assert not (pm / "mym_123456_v01_pm.flac").exists()
    assert list(pm.glob(".*partial*")) == []


def test_missing_directory_is_usage_error(monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, tmp_path)
    assert exc.value.code == 2
