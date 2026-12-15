import json
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import repair_tools.join_audio as ja

SR = 48000


def write_parts(
    folder: Path, stem: str, n_parts=2, part_sec=2.0, overlap_sec=0.5, sr=SR, seed=0, numbers=None
):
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
        number = numbers[i] if numbers else i + 1
        path = folder / f"{stem}p{number:02d}_em.flac"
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

    assert [r["status"] for r in results] == ["joined"]
    assert joined_path(package).exists()
    assert leftover_partials(package) == []


def test_failed_qc_is_kept_under_qcfail_name(package, monkeypatch):
    real_validate = ja.validate_stitched_output

    def failing_validate(*args, **kwargs):
        _, summary = real_validate(*args, **kwargs)
        summary["all_passed"] = False
        return False, summary

    monkeypatch.setattr(ja, "validate_stitched_output", failing_validate)
    results = ja.process_bag(package)

    assert [r["status"] for r in results] == ["qc_failed"]
    assert results[0]["exit_code"] == ja.EXIT_QC_FAILED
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


def test_rerun_skips_joined_sequence(package):
    ja.process_bag(package)
    results = ja.process_bag(package)

    assert [r["status"] for r in results] == ["skipped"]


def test_rerun_does_not_redo_a_qcfail_awaiting_review(package, monkeypatch):
    ja.qcfail_path_for(joined_path(package)).write_bytes(b"earlier failed join")
    monkeypatch.setattr(ja, "audio_to_float", lambda *a, **k: pytest.fail("should not decode"))

    results = ja.process_bag(package)

    assert [r["status"] for r in results] == ["needs_review"]
    assert results[0]["exit_code"] == ja.EXIT_QC_FAILED


def test_sample_rate_mismatch_is_bad_input(tmp_path):
    folder = tmp_path / "123456" / "data" / "EditMasters"
    write_parts(folder, "mym_123456_v01f01r01s01")
    data, _ = sf.read(str(folder / "mym_123456_v01f01r01s01p02_em.flac"))
    sf.write(str(folder / "mym_123456_v01f01r01s01p02_em.flac"), data, 44100, subtype="PCM_24")

    results = ja.process_bag(tmp_path / "123456")

    assert [r["status"] for r in results] == ["bad_input"]
    assert "sample rate" in results[0]["message"]
    assert not joined_path(tmp_path / "123456").exists()


def test_missing_middle_part_is_bad_input(tmp_path):
    folder = tmp_path / "123456" / "data" / "EditMasters"
    write_parts(folder, "mym_123456_v01f01r01s01", numbers=[1, 3])

    results = ja.process_bag(tmp_path / "123456")

    assert [r["status"] for r in results] == ["bad_input"]
    assert "p02" in results[0]["message"]


def test_single_part_is_bad_input(tmp_path):
    folder = tmp_path / "123456" / "data" / "EditMasters"
    write_parts(folder, "mym_123456_v01f01r01s01", n_parts=1)

    results = ja.process_bag(tmp_path / "123456")

    assert [r["status"] for r in results] == ["bad_input"]
    assert not joined_path(tmp_path / "123456").exists()


def test_error_in_one_sequence_does_not_stop_the_others(tmp_path, monkeypatch):
    folder = tmp_path / "123456" / "data" / "EditMasters"
    write_parts(folder, "mym_123456_v01f01r01s01", seed=1)
    write_parts(folder, "mym_123456_v02f01r01s01", seed=2)
    real_overlap = ja.find_part_overlap
    calls = []

    def flaky_overlap(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("boom")
        return real_overlap(*args, **kwargs)

    monkeypatch.setattr(ja, "find_part_overlap", flaky_overlap)
    results = ja.process_bag(tmp_path / "123456")

    assert sorted(r["status"] for r in results) == ["error", "joined"]
    assert ja.overall_exit_code(results) == ja.EXIT_ERROR
    assert list((tmp_path / "123456").rglob("*.partial*")) == []


def test_dry_run_writes_nothing(package):
    before = sorted(package.rglob("*"))
    results = ja.process_bag(package, dry_run=True)

    assert [r["status"] for r in results] == ["dry_run"]
    assert results[0]["seams"][0]["overlap_samples"] == int(0.5 * SR)
    assert sorted(package.rglob("*")) == before


def run_main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["join_audio", *argv])
    return ja.main()


def test_main_prints_one_json_line_per_sequence(package, monkeypatch, capsys):
    code = run_main(monkeypatch, "-p", str(package))

    lines = capsys.readouterr().out.splitlines()
    assert code == ja.EXIT_OK
    assert len(lines) == 1
    result = json.loads(lines[0])
    assert result["status"] == "joined"
    assert result["output"] == str(joined_path(package).resolve())


def test_main_package_with_no_parts_reports_nothing_to_do(tmp_path, monkeypatch, capsys):
    pkg = tmp_path / "123456"
    (pkg / "data" / "PreservationMasters").mkdir(parents=True)
    (pkg / "data" / "PreservationMasters" / "x_pm.flac").write_bytes(b"x")

    code = run_main(monkeypatch, "-p", str(pkg))

    assert code == ja.EXIT_OK
    assert json.loads(capsys.readouterr().out)["status"] == "nothing_to_do"


def test_main_missing_package_exits_bad_input(tmp_path, monkeypatch, capsys):
    code = run_main(monkeypatch, "-p", str(tmp_path / "nope"))

    assert code == ja.EXIT_BAD_INPUT
    assert json.loads(capsys.readouterr().out)["status"] == "bad_input"


def test_main_without_package_or_directory_is_usage_error(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch)

    assert exc.value.code == ja.EXIT_USAGE


def test_overall_exit_code_takes_worst_outcome():
    def res(status):
        return {"exit_code": ja.STATUS_EXIT[status]}

    assert ja.overall_exit_code([]) == ja.EXIT_OK
    assert ja.overall_exit_code([res("joined"), res("skipped")]) == ja.EXIT_OK
    assert ja.overall_exit_code([res("joined"), res("bad_input")]) == ja.EXIT_BAD_INPUT
    assert ja.overall_exit_code([res("bad_input"), res("qc_failed")]) == ja.EXIT_QC_FAILED
    assert ja.overall_exit_code([res("qc_failed"), res("error")]) == ja.EXIT_ERROR
