import hashlib
from pathlib import Path

import pytest

import repair_tools.get_md5 as gm


@pytest.fixture
def package(tmp_path: Path):
    pm = tmp_path / "123456" / "data" / "PreservationMasters"
    pm.mkdir(parents=True)
    (pm / "a.flac").write_bytes(b"audio")
    return tmp_path / "123456"


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["get_md5", *argv])
    return gm.main()


def test_prints_checksum_lines(package, monkeypatch, capsys):
    assert run_main(monkeypatch, "--package", str(package), "--pm") == 0

    expected = hashlib.md5(b"audio").hexdigest()
    assert capsys.readouterr().out == f"{expected}  data/PreservationMasters/a.flac\n"


def test_unreadable_file_exits_nonzero(package, monkeypatch):
    monkeypatch.setattr(gm, "calculate_md5", lambda path: None)

    assert run_main(monkeypatch, "--package", str(package), "--pm") == 1


def test_no_package_is_usage_error(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, "--pm")
    assert exc.value.code == 2
