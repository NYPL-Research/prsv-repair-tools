import os
from pathlib import Path

import pytest

import repair_tools.check_size as cs


@pytest.fixture
def base(tmp_path: Path):
    big = tmp_path / "group" / "111111"
    big.mkdir(parents=True)
    (big / "f.bin").write_bytes(b"x" * 2048)
    small = tmp_path / "group" / "222222"
    small.mkdir()
    (small / "f.bin").write_bytes(b"x")
    return tmp_path


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["check_size", *argv])
    return cs.main()


def test_over_limit_exits_1(base, monkeypatch, capsys):
    limit_gb = str(1024 / 1024**3)
    assert run_main(monkeypatch, "-d", str(base), "--limit", limit_gb) == cs.EXIT_OVER_LIMIT
    out = capsys.readouterr().out
    assert "111111" in out and "222222" not in out


def test_under_limit_exits_0(base, monkeypatch):
    assert run_main(monkeypatch, "-d", str(base), "--limit", "1") == 0


def test_unreadable_folder_exits_3(base, monkeypatch):
    real_scandir = os.scandir

    def failing_scandir(path):
        if str(path).endswith("222222"):
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr(cs.os, "scandir", failing_scandir)
    assert run_main(monkeypatch, "-d", str(base), "--limit", "1") == cs.EXIT_INCOMPLETE


def test_missing_directory_is_usage_error(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, "-d", str(tmp_path / "nope"), "--limit", "1")
    assert exc.value.code == 2
