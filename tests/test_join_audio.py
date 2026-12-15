from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import repair_tools.join_audio as ja

SR = 48000


def write_parts(folder: Path, stem: str, n_parts=2, part_sec=2.0, overlap_sec=0.5, sr=SR, seed=0):
    """Writes overlapping FLAC parts cut from one noise signal; returns the part paths."""
    rng = np.random.default_rng(seed)
    step = part_sec - overlap_sec
    total = int((step * (n_parts - 1) + part_sec) * sr)
    # smoothed noise: aperiodic, so the overlap is unambiguous, and free of the
    # sample-to-sample jumps the seam check treats as clicks
    kernel = np.ones(64) / 64
    noise = rng.standard_normal((total + 63, 2)) * 0.5
    signal = np.stack(
        [np.convolve(noise[:, ch], kernel, mode="valid") for ch in range(2)], axis=1
    ).astype(np.float32)

    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(n_parts):
        start = int(i * step * sr)
        part = signal[start : start + int(part_sec * sr)]
        path = folder / f"{stem}p{i + 1:02d}_em.flac"
        sf.write(str(path), part, sr, subtype="PCM_24")
        paths.append(path)
    return paths


@pytest.fixture
def package(tmp_path: Path):
    pkg = tmp_path / "123456"
    write_parts(pkg / "data" / "EditMasters", "mym_123456_v01f01r01s01")
    return pkg


def em_folder(pkg: Path) -> Path:
    return pkg / "data" / "EditMasters"


def joined_path(pkg: Path) -> Path:
    return em_folder(pkg) / "mym_123456_v01f01r01s01_em.flac"


def leftover_partials(pkg: Path):
    return list(pkg.rglob("*.partial*"))


def test_join_writes_final_file_and_no_partial(package):
    results = ja.process_bag(package)

    assert [r["status"] for r in results] == ["PASS"]
    assert joined_path(package).exists()
    assert leftover_partials(package) == []


def test_failed_qc_is_kept_under_qcfail_name(package, monkeypatch):
    real_validate = ja.validate_stitched_output

    def failing_validate(*args, **kwargs):
        _, summary = real_validate(*args, **kwargs)
        summary["all_passed"] = False
        return False, summary

    monkeypatch.setattr(ja, "validate_stitched_output", failing_validate)
    ja.process_bag(package)

    assert not joined_path(package).exists()
    assert ja.qcfail_path_for(joined_path(package)).exists()
    assert leftover_partials(package) == []


def test_interrupted_join_leaves_no_files(package, monkeypatch):
    def interrupted(*args, **kwargs):
        ja.exit_on_sigterm(15, None)

    monkeypatch.setattr(ja, "validate_stitched_output", interrupted)
    with pytest.raises(SystemExit) as exc:
        ja.process_bag(package)

    assert exc.value.code == 143
    assert not joined_path(package).exists()
    assert leftover_partials(package) == []
