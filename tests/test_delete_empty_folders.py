from pathlib import Path

import pytest

import repair_tools.delete_empty_folders as def_


@pytest.fixture
def packages(tmp_path: Path):
    data = tmp_path / "123456" / "data"
    (data / "empty" / "nested_empty").mkdir(parents=True)
    (data / "ServiceCopies").mkdir()
    (data / "Preservation Masters").mkdir()
    (data / "full").mkdir()
    (data / "full" / "file.txt").write_text("content")
    return tmp_path


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["delete_empty_folders", *argv])
    return def_.main()


def test_lists_without_deleting_by_default(packages, monkeypatch):
    def no_input(*args):
        raise AssertionError("must not prompt")

    monkeypatch.setattr("builtins.input", no_input)

    assert run_main(monkeypatch, "--directory", str(packages)) == 0
    assert (packages / "123456" / "data" / "empty" / "nested_empty").exists()


def test_yes_deletes_nested_empty_folders_but_not_protected(packages, monkeypatch):
    data = packages / "123456" / "data"

    assert run_main(monkeypatch, "--directory", str(packages), "--yes") == 0

    assert not (data / "empty").exists()
    assert (data / "ServiceCopies").exists()
    assert (data / "Preservation Masters").exists()
    assert (data / "full" / "file.txt").exists()


def test_symlinked_folder_is_left_alone(packages, monkeypatch, tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = packages / "123456" / "data" / "link"
    link.symlink_to(target, target_is_directory=True)

    run_main(monkeypatch, "--directory", str(packages), "--yes")

    assert link.is_symlink()
    assert target.exists()


def test_delete_error_exits_nonzero(packages, monkeypatch):
    def failing_rmdir(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "rmdir", failing_rmdir)

    assert run_main(monkeypatch, "--directory", str(packages), "--yes") == 1
