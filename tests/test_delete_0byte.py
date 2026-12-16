from pathlib import Path

import pytest

import repair_tools.delete_0byte as d0


@pytest.fixture
def packages(tmp_path: Path):
    data = tmp_path / "123456" / "data"
    data.mkdir(parents=True)
    (data / "empty.txt").touch()
    (data / "full.txt").write_text("content")
    return tmp_path


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["delete_0byte", *argv])
    return d0.main()


def test_lists_without_deleting_by_default(packages, monkeypatch):
    def no_input(*args):
        raise AssertionError("must not prompt")

    monkeypatch.setattr("builtins.input", no_input)

    assert run_main(monkeypatch, "--directory", str(packages)) == 0
    assert (packages / "123456" / "data" / "empty.txt").exists()


def test_yes_deletes_only_empty_files(packages, monkeypatch):
    assert run_main(monkeypatch, "--directory", str(packages), "--yes") == 0
    assert not (packages / "123456" / "data" / "empty.txt").exists()
    assert (packages / "123456" / "data" / "full.txt").exists()


def test_symlink_to_empty_file_is_not_deleted(packages, monkeypatch):
    link = packages / "123456" / "data" / "link.txt"
    link.symlink_to(packages / "123456" / "data" / "empty.txt")

    run_main(monkeypatch, "--directory", str(packages), "--yes")

    assert link.is_symlink()


def test_delete_error_exits_nonzero(packages, monkeypatch):
    def failing_unlink(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    assert run_main(monkeypatch, "--directory", str(packages), "--yes") == 1
