from pathlib import Path

import pytest

import repair_tools.flatten_er as fe


@pytest.fixture
def collection(tmp_path: Path):
    coll = tmp_path / "M1234_ER"
    (coll / "Box 1" / "ER 1" / "objects").mkdir(parents=True)
    (coll / "Box 1" / ".DS_Store").write_bytes(b"x")
    (coll / "Box 2" / "ER 2").mkdir(parents=True)
    (coll / "Box 2" / "keep.txt").write_text("content")
    return coll


def run_main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["flatten_er", *argv])
    return fe.main()


def test_moves_nested_er_folders_to_root(collection, monkeypatch):
    assert run_main(monkeypatch, "-c", str(collection)) == 0

    assert (collection / "ER 1" / "objects").is_dir()
    assert (collection / "ER 1" / "metadata").is_dir()
    assert (collection / "ER 2" / "objects").is_dir()
    assert not (collection / "Box 1").exists()  # only .DS_Store was left
    assert (collection / "Box 2" / "keep.txt").exists()


def test_duplicate_names_are_conflicts_and_not_moved(collection, monkeypatch):
    (collection / "Box 3" / "ER 1").mkdir(parents=True)

    def no_input(*args):
        raise AssertionError("must not prompt")

    monkeypatch.setattr("builtins.input", no_input)

    assert run_main(monkeypatch, "-c", str(collection)) == 1
    assert (collection / "Box 1" / "ER 1").exists()
    assert (collection / "Box 3" / "ER 1").exists()
    assert not (collection / "ER 1").exists()
    assert (collection / "ER 2").exists()  # the rest still moves


def test_existing_root_folder_is_a_conflict(collection, monkeypatch):
    (collection / "ER 2").mkdir()

    assert run_main(monkeypatch, "-c", str(collection)) == 1
    assert (collection / "Box 2" / "ER 2").exists()


def test_dry_run_moves_nothing(collection, monkeypatch):
    assert run_main(monkeypatch, "-c", str(collection), "--dry-run") == 0
    assert (collection / "Box 1" / "ER 1").exists()
    assert not (collection / "ER 1").exists()


def test_missing_collection_is_usage_error(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, "-c", str(tmp_path / "nope"))
    assert exc.value.code == 2
